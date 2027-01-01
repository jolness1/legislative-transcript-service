"""Validated immutable Tracker snapshots. No upstream activity on transcript reads."""

import json
import os
import re
import time
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .store import digest

SCOPES = {2: (20251, 69), 3: (20271, 70)}
MAX_BYTES = 32 * 1024 * 1024


def require(ok, message="invalid reference data"):
    if not ok:
        raise ValueError(message)


def unique(pairs):
    result = {}
    for k, v in pairs:
        require(k not in result, "duplicate JSON key")
        result[k] = v
    return result


def parse(raw):
    return json.loads(
        raw.decode("utf8"), object_pairs_hook=unique, parse_constant=lambda _: require(False)
    )


def positive(n):
    require(type(n) is int and 0 < n < 2**53, "invalid ID")
    return n


def instant(value):
    t = datetime.fromisoformat(value)
    require(t.tzinfo is not None)
    return t.astimezone(UTC)


def check_manifest(m, session):
    require(
        positive(m["schema_version"]) == 1
        and positive(m["session_id"]) == session
        and session in SCOPES
    )
    require((positive(m["session_ordinal"]), positive(m["legislature_ordinal"])) == SCOPES[session])
    require(positive(m["legislature_id"]) == 3 if session == 3 else positive(m["legislature_id"]))
    for k in ("roster", "bills"):
        require(re.fullmatch("[0-9a-f]{64}", m[k]["sha256"]))
        require(instant(m[k]["observed_at"]) <= instant(m["checked_at"]))


def dates(row):
    a, b = row["start"], row["end"]
    if row["basis"] == "observed":
        require(a is None and b is None)
    else:
        require(row["basis"] == "effective")
        for v in (a, b):
            if v is not None:
                require(date.fromisoformat(v).isoformat() == v)
        require(a is None or b is None or a < b, "invalid effective range")


def validate(m, r, b):
    for obj in (r, b):
        require(
            positive(obj["schema_version"]) == 1 and positive(obj["session_id"]) == m["session_id"]
        )
    require(positive(r["legislature_id"]) == m["legislature_id"])
    for key in ("standing", "nonstanding", "staff", "leadership"):
        require(r["coverage"][key] in ("complete", "partial", "unavailable"))

    def ids(rows, scoped=False):
        require(isinstance(rows, list))
        found = set()
        for row in rows:
            kind = row["kind"] if scoped else None
            require(not scoped or kind in ("standing", "nonstanding"))
            key = (kind, positive(row["id"])) if scoped else positive(row["id"])
            require(key not in found, "duplicate entity")
            found.add(key)
        return found

    people = ids(r["legislators"])
    staff = ids(r["staff"])
    committees = ids(r["committees"], True)
    for row in r["committees"]:
        require(row["chamber"] in ("H", "S", None) and isinstance(row["code"], str))
    for row in r["legislators"] + r["staff"]:
        require(isinstance(row["name"], str) and row["name"].strip())
    for row in r["legislators"]:
        require(
            isinstance(row["aliases"], list) and all(isinstance(v, str) for v in row["aliases"])
        )
        require(isinstance(row["terms"], list))
        for t in row["terms"]:
            dates(t)
            require(t["chamber"] in ("H", "S", None))
            if t["district"] is not None:
                positive(t["district"])
    for row in r["staff"]:
        dates(row)
    for table, fk, valid in (
        ("memberships", "legislator_id", people),
        ("staff_memberships", "staff_id", staff),
    ):
        ids(r[table], True)
        for row in r[table]:
            dates(row)
            require((row["kind"], positive(row["committee_id"])) in committees)
            if row[fk] is not None:
                require(positive(row[fk]) in valid, "dangling member")
    ids(b["bills"])
    for row in b["bills"]:
        if row["number"] is not None:
            positive(row["number"])
        others = row["cosponsor_ids"]
        require(others is None or isinstance(others, list))
        for n in [row["sponsor_id"], row["carrier_id"], *(others or [])]:
            if n is not None:
                require(positive(n) in people, "dangling bill role")


def snapshot(db, key):
    row = db.execute("SELECT * FROM reference_pairs WHERE id=?", (key,)).fetchone()
    require(row and digest(row["manifest"]) == key, "unknown reference snapshot")
    m = parse(row["manifest"])
    check_manifest(m, row["session"])
    result = {"id": key, "manifest": m}
    for k in ("roster", "bills"):
        raw = db.execute("SELECT body FROM reference_objects WHERE hash=?", (row[k],)).fetchone()[0]
        require(digest(raw) == m[k]["sha256"], "reference checksum mismatch")
        result[k] = parse(raw)
    return result


def health(db, minutes, now=None):
    now = now or datetime.now(UTC)
    reports = []
    for row in db.execute("SELECT * FROM reference_sync"):
        report = dict(row)
        report.pop("etag")
        report.pop("origin")
        if row["current"]:
            pair = snapshot(db, row["current"])
            m = pair["manifest"]
            report.update(coverage=pair["roster"]["coverage"], checked_at=m["checked_at"])
            for k, limit in (("roster", 86400), ("bills", minutes * 120)):
                seconds = (now - instant(m[k]["observed_at"])).total_seconds()
                report[k] = {"age_seconds": int(seconds), "stale": seconds > limit or seconds < 0}
        reports.append(report)
    return reports


def download(http, url, headers):
    for attempt in range(3):
        try:
            with http.stream("GET", url, headers=headers, follow_redirects=False) as res:
                if res.status_code == 304:
                    return None, res.headers.get("etag")
                if res.status_code == 429 or res.status_code >= 500:
                    raise httpx.ReadError("transient reference failure")
                res.raise_for_status()
                raw = bytearray()
                for chunk in res.iter_bytes():
                    raw.extend(chunk)
                    require(len(raw) <= MAX_BYTES, "reference too large")
                return bytes(raw), res.headers.get("etag")
        except httpx.TransportError:
            if attempt == 2:
                raise
            time.sleep(2**attempt)
    raise ValueError("reference unavailable")


def sync(db, settings, session, local=None, *, transport=None, due=False, now=None):
    now = now or datetime.now(UTC)
    require(
        session in SCOPES and (session != 2 or local is not None),
        "history requires local snapshots",
    )
    base = settings.reference_base or ""
    prefix = f"reference/v1/sessions/{session}/"
    old = db.execute("SELECT * FROM reference_sync WHERE session=?", (session,)).fetchone()
    origin = digest((str(Path(local).resolve()) if local else base).encode())
    same = old and old["current"] and old["origin"] == origin
    queued = db.execute("SELECT 1 FROM reference_refresh WHERE session=?", (session,)).fetchone()
    if (
        same
        and due
        and not queued
        and not old["error"]
        and (now - instant(old["checked"])).total_seconds() < settings.reference_minutes * 60
    ):
        return old["current"]
    try:
        headers = {}
        if not local:
            u = urlsplit(base)
            require(
                settings.environment != "fixtures"
                and u.scheme == "https"
                and u.hostname
                and not (u.username or u.password or u.query or u.fragment),
                "configure HTTPS reference_base",
            )
            token = os.environ.get("TRACKER_REFERENCE_TOKEN")
            require(
                token and token != os.environ.get("TRANSCRIPT_API_TOKEN"),
                "use dedicated TRACKER_REFERENCE_TOKEN",
            )
            headers = {"Authorization": "Bearer " + (token or "")}
        with httpx.Client(transport=transport, timeout=15, trust_env=False) as http:

            def get(name, conditional=False):
                if local:
                    with (Path(local) / prefix / name).open("rb") as f:
                        raw = f.read(MAX_BYTES + 1)
                        require(len(raw) <= MAX_BYTES)
                        return raw, None
                h = headers.copy()
                if conditional and same and old["etag"] and not queued:
                    prior = snapshot(db, old["current"])["manifest"]
                    if (now - instant(prior["roster"]["observed_at"])).total_seconds() < 86400:
                        h["If-None-Match"] = old["etag"]
                raw, tag = download(http, base.rstrip("/") + "/" + prefix + name, h)
                require(raw is not None or "If-None-Match" in h)
                return raw, tag

            raw, etag = get("latest.json", True)
            if raw is None:
                raw = db.execute(
                    "SELECT manifest FROM reference_pairs WHERE id=?", (old["current"],)
                ).fetchone()[0]
                etag = etag or old["etag"]
            m = parse(raw)
            check_manifest(m, session)
            if same and not local:
                require(
                    instant(m["checked_at"])
                    >= instant(snapshot(db, old["current"])["manifest"]["checked_at"]),
                    "older manifest",
                )
            blobs = {}
            for k in ("roster", "bills"):
                sha = m[k]["sha256"]
                cached = db.execute(
                    "SELECT body FROM reference_objects WHERE hash=?", (sha,)
                ).fetchone()
                blobs[k] = cached[0] if cached else get(k + "/" + sha + ".json")[0]
                require(digest(blobs[k]) == sha, "reference checksum mismatch")
            validate(m, parse(blobs["roster"]), parse(blobs["bills"]))
        key = digest(raw)
        with db:
            db.execute("BEGIN IMMEDIATE")
            for body in blobs.values():
                db.execute(
                    "INSERT OR IGNORE INTO reference_objects VALUES(?,?)", (digest(body), body)
                )
            db.execute(
                "INSERT OR IGNORE INTO reference_pairs VALUES(?,?,?,?,?)",
                (key, session, raw, m["roster"]["sha256"], m["bills"]["sha256"]),
            )
            db.execute(
                "INSERT OR REPLACE INTO reference_sync VALUES(?,?,?,NULL,?,?)",
                (session, key, now.isoformat(), etag, origin),
            )
            db.execute("DELETE FROM reference_refresh WHERE session=?", (session,))
        return key
    except (ValueError, KeyError, TypeError, AttributeError, OSError, httpx.HTTPError) as exc:
        with db:
            db.execute(
                "INSERT INTO reference_sync(session,error) VALUES(?,?) ON CONFLICT(session) DO UPDATE SET error=excluded.error",
                (session, type(exc).__name__),
            )
        raise ValueError("reference sync failed, previous snapshot preserved") from None
