"""Pinned, private benchmark selections. No historical discovery."""

import json
import sqlite3
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from .ingest import Missing, checked
from .montana import EXCLUDED, PUBLIC, STREAM, listing_date, uuid

ROOT = Path(".state/benchmark")


@dataclass(frozen=True)
class Target:
    meeting: int
    code: str
    day: str
    item: str
    duration: int
    reason: str
    archived: str | None = None
    legislature: int | None = None

    @property
    def asset(self):
        return self.archived or self.item

    @property
    def player(self):
        return "https://streaming-video.legmt.gov/browse/item/" + self.item

    @property
    def folder(self):
        return ROOT / ("historical" if not self.legislature else "interim") / self.asset


TARGETS = {
    "judiciary": Target(
        97,
        "JUH",
        "2025-01-10",
        "4dde8041-7552-4359-8235-873df1f1bf7a",
        14070,
        "Owner-selected HB 121, many speakers, count unverified. Hearing 00:02:05–03:22:03.",
    ),
    "senate": Target(
        1513,
        "CWS",
        "2025-02-18",
        "8213e14e-a81f-48d3-82a2-ad15c91e5167",
        7861,
        "First three reviewed passages, substantial CC omissions",
    ),
    "house": Target(
        1512,
        "CWH",
        "2025-02-18",
        "a183c30a-36f9-4b63-ba34-c673fa3fca48",
        4887,
        "Floor introductions and bill numbers",
    ),
    "agriculture": Target(
        629,
        "AGH",
        "2025-02-18",
        "a737dea7-c9b5-4a7a-a45b-bf7fa0ef3b02",
        2168,
        "Committee testimony following recess",
    ),
    "government": Target(
        101,
        "IBC-A",
        "2026-12-15",
        "1989416d-c9c5-40dd-acc7-845a41708808",
        19800,
        "Pre-session, figures and recess",
        "3c29ac5e-2a84-4ee9-bfca-e3aac7df1836",
        2,
    ),
    "resources": Target(
        137,
        "IBC-C",
        "2026-12-15",
        "c4925f2f-cedf-416c-8149-9addd4008900",
        27300,
        "Long pre-session and rapid exchanges",
        "ea871d91-7fd9-480d-8b0b-419a73bf83ec",
        2,
    ),
}


def inventory(name):
    t = TARGETS[name]
    db = Path(".state/fixtures/media.sqlite")
    matched = False
    if db.is_file():
        con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            matched = bool(
                con.execute(
                    """SELECT 1 FROM meetings m JOIN meeting_asset_links l ON m.key=l.meeting
             JOIN item_assets i ON i.asset=l.asset WHERE m.meeting_id=? AND m.day=? AND m.code=? AND i.item=? AND i.asset=?""",
                    (t.meeting, t.day, t.code, t.item, t.asset),
                ).fetchone()
            )
        finally:
            con.close()
    return asdict(t) | {
        "asset": t.asset,
        "player": t.player,
        "session_id": None if t.legislature else 2,
        "chamber": None if t.legislature else "SENATE" if t.code == "CWS" else "HOUSE",
        "fixture_match": matched,
        "bill_markers": None if t.legislature else True,
        "marker_note": "HB 121 label; no numeric ID assumed"
        if name == "judiciary"
        else "check current event revision",
    }


async def resolve(t, settings, request):
    if t not in TARGETS.values() or not uuid(t.item) or not uuid(t.asset):
        raise Missing("not allowlisted")
    kind = "nonStandingCommittee" if t.legislature else "standingCommittee"
    body = {"meetingDate": t.day}
    if t.legislature:
        settings.check(date.fromisoformat(t.day), 3)
        if t.code not in settings.nonstanding_codes:
            raise Missing("outside committee allowlist")
    else:
        body["sessionIds"] = [2]

    async def search(endpoint, body):
        page = json.loads(await request(f"{PUBLIC}/{endpoint}/search?limit=150&offset=0", body))
        if not page.get("last"):
            raise Missing("incomplete metadata")
        return page["content"]

    rows = await search("committees/v1/" + kind + "Meetings", body)
    row = next((r for r in rows if r["id"] == t.meeting), None)
    if (
        not row
        or row["meetingTime"][:10] != t.day
        or str(row.get("status")).lower() in ("canceled", "cancelled")
    ):
        raise Missing("meeting mismatch")
    committee = row[kind]
    if committee["committeeDetails"]["committeeCode"]["code"] != t.code or (
        committee.get("legislatureId") != t.legislature
        if t.legislature
        else committee.get("sessionId") != 2
    ):
        raise Missing("committee mismatch")
    links = await search("media/v1/meetingMediaLinks", {kind + "MeetingIds": [t.meeting]})
    if not any(
        r.get(kind + "MeetingId") == t.meeting and uuid(r.get("nomadAssetUuid")) == t.asset
        for r in links
    ):
        raise Missing("official link mismatch")
    item = json.loads(await request(STREAM + "/item/" + t.item, None))
    v = item.get("video") or {}
    if (
        uuid(item.get("itemId")) != t.item
        or uuid(v.get("assetId")) != t.asset
        or v.get("liveOutputStatus") == 1
        or not v.get("fullHlsUrl")
        or not item.get("title")
        or EXCLUDED.search(item["title"])
    ):
        raise Missing("not the selected archive")
    if t.legislature and (
        listing_date(item["title"]) != date.fromisoformat(t.day)
        or (item.get("committee") or {}).get("description") != t.code
    ):
        raise Missing("item mismatch")
    checked(v["fullHlsUrl"])
    return v["fullHlsUrl"], next(
        (
            s["fullUrl"]
            for s in item.get("subtitles") or []
            if s.get("fullUrl") and s.get("language", "").startswith("en")
        ),
        None,
    )
