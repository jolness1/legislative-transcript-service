import asyncio
import json
import random
import re
import time
from datetime import UTC, date, datetime
from email.utils import parsedate_to_datetime

import httpx

from .montana import (
    EXCLUDED,
    KINDS,
    PUBLIC,
    STREAM,
    catalog,
    link,
    listing_date,
    observe_item,
    reconcile,
    record,
    schedule,
    uuid,
)
from .replay import LIMIT, sanitize


class SourceError(Exception):
    def __init__(self, reason, delay=0):
        super().__init__(reason)
        self.delay = delay


def retry_delay(value):
    try:
        return max(0, int(value))
    except ValueError:
        try:
            return max(0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            return 0


class Client:
    """Single sequential metadata worker. Only fixed read routes can issue requests."""

    def __init__(self, http, settings, queue):
        self.http, self.settings, self.queue = http, settings, queue
        self.db = queue.db
        self.next_request = 0.0

    async def request(self, job, url, body=None, *, item=False):
        self.queue.heartbeat(job)
        await asyncio.sleep(max(0, self.next_request - time.monotonic()))
        self.next_request = time.monotonic() + self.settings.interval_seconds * random.uniform(
            1, 1.2
        )
        method = "GET" if body is None else "POST"
        status = delay = 0
        data = target = state = None
        outcome = "ok"
        try:
            async with asyncio.timeout(45):
                async with self.http.stream(
                    method, url, json=body, follow_redirects=False
                ) as response:
                    status = response.status_code
                    delay = retry_delay(response.headers.get("retry-after", ""))
                    if status != 200:
                        outcome = {
                            204: "empty",
                            404: "not_ready",
                            401: "access",
                            403: "access",
                            429: "throttled",
                        }.get(status, "upstream" if status >= 500 else "unexpected_status")
                    else:
                        raw = bytearray()
                        async for chunk in response.aiter_bytes():
                            raw.extend(chunk)
                            if len(raw) > LIMIT:
                                raise ValueError("response too large")
                        if raw:
                            data = sanitize(json.loads(raw))
                            if not isinstance(data, dict):
                                raise ValueError("expected object")
                        else:
                            outcome = "empty"
        except (httpx.HTTPError, TimeoutError):
            outcome = "network"
        except (ValueError, RecursionError):
            outcome = "malformed"
        observed = datetime.now(UTC).isoformat()
        with self.db:
            if item and outcome == "ok" and isinstance(data, dict):
                try:
                    if job["target"] not in (
                        uuid(data.get("itemId")),
                        uuid((data.get("video") or {}).get("assetId")),
                    ):
                        raise ValueError("unrelated item")
                    target, state = observe_item(self.db, data, observed)
                    reconcile(self.db)
                except (ValueError, KeyError, TypeError, AttributeError):
                    outcome = "malformed"
            record(
                self.db,
                self.settings.root,
                observed,
                method,
                url,
                body,
                status,
                data,
                outcome,
                target,
                state,
            )
        if outcome != "ok":
            raise SourceError(outcome, delay)
        return data, observed

    async def search(self, job, endpoint, body):
        # A crash or truncated search leaves the attempt explicitly incomplete.
        with self.db:
            attempt = self.db.execute(
                "INSERT INTO searches(job,endpoint,attempt) VALUES(?,?,?)",
                (job["id"], endpoint, job["attempts"]),
            ).lastrowid
        rows = await self._pages(job, endpoint, body)
        with self.db:
            self.db.execute("UPDATE searches SET complete=1 WHERE id=?", (attempt,))
        return rows

    async def _pages(self, job, endpoint, body):
        seen: set[int] = set()
        rows = []
        for page in range(self.settings.max_pages):
            url = f"{PUBLIC}/{endpoint}/search?limit=150&offset={page}"
            if endpoint == "media/v1/indexMarkers":
                url += "&sort=timeStamp%2Casc"
            data, observed = await self.request(job, url, body)
            content = data.get("content")
            if not isinstance(content, list) or data.get("number", page) != page:
                raise SourceError("invalid_page")
            before = len(seen)
            for row in content:
                if row["id"] not in seen:
                    rows.append((row, observed))
                    seen.add(row["id"])
            if content and len(seen) == before:
                raise SourceError("repeated_page")
            if data.get("last", page + 1 >= data.get("totalPages", page + 1)):
                if len(seen) < data.get("totalElements", 0):
                    raise SourceError("incomplete")
                return rows
            if not content:
                break
        raise SourceError("incomplete")

    async def inspect(self, job, params):
        key = uuid(job["target"])
        if not key:
            raise SourceError("invalid_id")
        try:
            await self.request(job, f"{STREAM}/item/{key}", item=True)
        except SourceError as exc:
            slug = params.get("slug") or ""
            if str(exc) not in ("empty", "not_ready") or not re.fullmatch(r"meeting-[\w-]+", slug):
                raise
            await self.request(job, f"{STREAM}/item/{slug}", item=True)

    async def discover(self, job, day):
        revision = job["input_revision"]
        failures = []
        for kind, field in KINDS.items():
            try:
                body = {"meetingDate": day.isoformat()}
                if kind == "standing":
                    body["sessionIds"] = [3]
                rows = await self.search(job, "committees/v1/" + field + "Meetings", body)
                ids = []
                with self.db:
                    for row, at in rows:
                        if schedule(self.db, self.settings, kind, row, 3, at, day):
                            ids.append(row["id"])
                    reconcile(self.db)
                if not ids:
                    continue
                links = await self.search(
                    job, "media/v1/meetingMediaLinks", {field + "MeetingIds": ids}
                )
                with self.db:
                    for row, at in links:
                        if row.get(field + "MeetingId") in ids:
                            asset = link(self.db, row, at)
                            if asset:
                                self.queue.add("inspect_recording", asset, revision, {})
                    reconcile(self.db)
            except SourceError as exc:
                if exc.delay or str(exc) in ("access", "throttled"):
                    raise
                failures.append(exc)
        config, _ = await self.request(job, STREAM + "/config")
        group = uuid(config["homeMediaGroup"]["id"])
        if not group or config.get("requireLogin"):
            raise SourceError("unavailable_catalog")
        data, _ = await self.request(job, f"{STREAM}/group/{group}")
        with self.db:
            for key, row in catalog(data).items():
                title = row.get("title") or ""
                if listing_date(title) == day and not EXCLUDED.search(title):
                    self.queue.add("inspect_recording", key, revision, {"slug": row.get("slug")})
        if failures:
            raise failures[0]

    async def refresh(self, job, day, kind):
        from .events import reconcile as reconcile_events

        field = KINDS[kind]
        body = {"meetingDate": day.isoformat()}
        if kind == "standing":
            body["sessionIds"] = [3]
        rows = await self.search(job, "committees/v1/" + field + "Meetings", body)
        with self.db:
            ids = [
                row["id"]
                for row, at in rows
                if schedule(self.db, self.settings, kind, row, 3, at, day)
            ]
        if not ids:
            return
        links = await self.search(job, "media/v1/meetingMediaLinks", {field + "MeetingIds": ids})
        valid = []
        with self.db:
            for row, at in links:
                if row.get(field + "MeetingId") in ids and link(self.db, row, at):
                    valid.append(row)
            reconcile(self.db)
        if valid:
            marker_field = "meetingMediaLink" + field[0].upper() + field[1:] + "MeetingIds"
            markers = await self.search(job, "media/v1/indexMarkers", {marker_field: ids})
            reconcile_events(self.db, self.settings.root, valid, [m for m, _ in markers])

    async def drain(self, owner):
        while job := self.queue.claim(owner):
            try:
                params = json.loads(job["parameters"])
                day = date.fromisoformat(job["input_revision"].split("/")[0])
                self.settings.check(day, 3)
                if params.get("session", 3) != 3:
                    raise ValueError("unsupported session")
                if job["type"] == "discover":
                    await self.discover(job, day)
                elif job["type"] == "reconcile_events":
                    await self.refresh(job, day, params["kind"])
                elif job["type"] == "inspect_recording":
                    await self.inspect(job, params)
                else:
                    raise ValueError("unsupported job")
            except SourceError as exc:
                self.queue.finish(job, str(exc), exc.delay)
                if exc.delay or str(exc) in ("access", "throttled"):
                    return
            except (ValueError, TypeError, KeyError, AttributeError):
                self.queue.finish(job, "invalid_metadata")
            else:
                self.queue.finish(job)
