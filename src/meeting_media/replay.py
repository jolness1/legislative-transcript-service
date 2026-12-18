"""Read collector metadata in capture order. Never extract ZIP entries to disk."""

import json
import re
from datetime import UTC, date, datetime
from pathlib import PurePosixPath
from urllib.parse import urlsplit
from zipfile import ZipFile

from .montana import KINDS, catalog, link, observe_item, reconcile, record, schedule, uuid
from .store import digest

LIMIT = 16 * 1024**2
LABELS = {
    "streaming_config",
    "streaming_catalog",
    "standingCommitteeMeetings",
    "nonStandingCommitteeMeetings",
    "meetingMediaLinks",
    "item",
    "item_slug",
}
PRIVATE = re.compile(
    "email|cookie|authorization|token|password|headers|signature|secret", re.IGNORECASE
)


def sanitize(value):
    if isinstance(value, dict):
        return {k: sanitize(v) for k, v in value.items() if not PRIVATE.search(k)}
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    if isinstance(value, str):
        value = re.sub(r"(https?://)[^/\s]+@", r"\1", value)
        value = re.sub(r"(https?://[^?\s#]+)[?#]\S*", r"\1", value)
        return re.sub(r"\S+@\S+", "[redacted]", value)
    return value


def clean_url(url):
    u = urlsplit(url)
    return f"{u.scheme}://{u.hostname}{u.path}" + (
        "?" + "&".join(re.findall(r"(?:limit|offset)=\d+", u.query))
        if u.query and "limit=" in u.query
        else ""
    )


def captures(path, *, media=False, labels=LABELS):
    if path.suffix == ".jsonl":
        with path.open() as f:
            for line in f:
                r = json.loads(line)
                r["url"] = clean_url(r["url"])
                r["data"] = sanitize(r["data"])
                r["body"] = sanitize(r["body"])
                yield r
        return
    labels = {"master", "subtitle_playlist", "caption", "item", "item_slug"} if media else labels
    seen = set()
    with ZipFile(path) as z:
        indexes = [
            p
            for p in z.namelist()
            if p.endswith("/observations.jsonl") and not p.startswith("__MACOSX/")
        ]
        if len(indexes) != 1 or z.getinfo(indexes[0]).file_size > 128 * 1024**2:
            raise ValueError("invalid collector index")
        root = PurePosixPath(indexes[0]).parent
        total = 0
        with z.open(indexes[0]) as f:
            for line in f:
                r = json.loads(line)
                if r["kind"] != "http" or r["label"].split(":")[0] not in labels:
                    continue
                kind = r["label"].split(":")[0]
                if media:
                    if r.get("status") != 200 or not r.get("blob"):
                        continue
                    if kind not in ("item", "item_slug") and not any(
                        prefix in r["url"] for prefix in ("/pmc/", "/mc/")
                    ):
                        continue
                    key = (clean_url(r["url"]), r["blob"])
                    if key in seen:
                        continue
                    seen.add(key)
                data = None
                if r.get("blob"):
                    name = root / r["blob"]
                    if name.is_absolute() or ".." in name.parts or name.parent != root / "blobs":
                        raise ValueError("unsafe blob path")
                    info = z.getinfo(str(name))
                    total += info.file_size
                    if info.file_size > LIMIT or total > 2 * 1024**3:
                        raise ValueError("collector size limit")
                    raw = z.read(info)
                    if re.fullmatch("[a-f0-9]{64}", name.stem) and digest(raw) != name.stem:
                        raise ValueError("blob hash mismatch")
                    if media and kind not in ("item", "item_slug"):
                        data = raw
                    elif raw:
                        try:
                            data = sanitize(json.loads(raw))
                        except ValueError:
                            r["malformed"] = True
                yield {
                    "label": r["label"],
                    "observed": r["observed_at_utc"],
                    "method": r["method"],
                    "url": clean_url(r["url"]),
                    "body": sanitize(r["body"]),
                    "status": r.get("status") or 0,
                    "data": data,
                    "malformed": r.get("malformed", False),
                }


def replay(db, settings, path):
    if settings.environment != "fixtures":
        raise ValueError("replay requires fixtures")
    count = 0
    for r in captures(path):
        label = r["label"].split(":")[0]
        data = r["data"]
        body = r["body"]
        observed = datetime.fromisoformat(r["observed"]).astimezone(UTC).isoformat()
        status = r["status"]
        target = state = None
        outcome = "ok"
        with db:
            if not 200 <= status < 300:
                outcome = "http_error"
            elif r.get("malformed"):
                outcome = "malformed"
            elif status == 204 or data is None:
                outcome = "empty"
            elif label == "streaming_config":
                target = uuid(data["homeMediaGroup"]["id"])
            elif label == "streaming_catalog":
                target = str(len(catalog(data)))
            elif label in ("item", "item_slug"):
                try:
                    target, state = observe_item(db, data, observed)
                except (ValueError, KeyError, TypeError, AttributeError):
                    outcome = "malformed"
            elif label == "meetingMediaLinks":
                for row in data["content"]:
                    link(db, row, observed)
            else:
                kind = next(k for k, v in KINDS.items() if label == v + "Meetings")
                session = body.get("sessionIds", [3])[0]
                day = date.fromisoformat(body["meetingDate"])
                if day.year == 2025 and kind == "nonstanding":
                    session = 2
                settings.check(day, session)
                for row in data["content"]:
                    schedule(db, settings, kind, row, session, observed, day)
            record(
                db,
                settings.root,
                observed,
                r["method"],
                r["url"],
                body,
                status,
                data,
                outcome,
                target,
                state,
            )
        count += 1
    with db:
        reconcile(db)
    return count


async def replay_media(settings, path):
    from .ingest import Missing, ingest
    from .montana import EXCLUDED

    if settings.environment != "fixtures" or path.suffix != ".zip":
        raise ValueError("media replay requires a fixtures ZIP")
    items = {}
    bodies = {}
    for r in captures(path, media=True):
        data = r["data"]
        if isinstance(data, bytes):
            bodies[r["url"]] = data
        elif isinstance(data, dict):
            video = data.get("video") or {}
            asset = uuid(video.get("assetId"))
            if (
                asset
                and (video.get("fullHlsUrl") or data.get("subtitles"))
                and not EXCLUDED.search(data.get("title") or "")
            ):
                items[asset] = data

    async def fetch(url):
        try:
            return bodies[clean_url(url)]
        except KeyError:
            raise Missing("not captured") from None

    for asset, item in items.items():
        try:
            yield asset, await ingest(item, fetch, settings.root)
        except (ValueError, Missing) as exc:
            yield asset, str(exc)
