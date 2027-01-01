"""Private official marker reconciliation. Never infer bill discussion from an agenda."""

import json
import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta

from .ingest import fingerprint, write
from .models import Event, Proceeding
from .montana import KINDS, MOUNTAIN, uuid
from .replay import captures
from .store import canonical
from .verify import revision_dir


def local_time(value):
    when = datetime.fromisoformat(value)
    if not when.tzinfo:
        when = when.replace(tzinfo=MOUNTAIN)
    return when.astimezone(UTC)


def classify(label):
    for pattern, name in [
        (r"^(?:\d+\.\s*)?first reading", "first_reading"),
        (r"^(?:\d+\.\s*)?second reading", "second_reading"),
        (r"^(?:\d+\.\s*)?third reading", "third_reading"),
        (r"^call to order", "opening"),
        (r"^reconven", "reconvened"),
        (r"^(?:brief )?recess", "recess"),
        (r"^adjo[u]?rn", "adjournment"),
        (r"^executive action", "executive_action"),
        (r"^\d+\. ", "order_of_business"),
    ]:
        if re.search(pattern, label.strip(), re.IGNORECASE):
            return name
    return "marker"


def derive(meeting, link, markers, revision, duration):
    asset = uuid(link["nomadAssetUuid"])
    if not asset:
        raise ValueError("unresolved link")
    recording = "mtleg:asset:" + asset
    floor = meeting["code"] in ("CWH", "CWS")
    ordered = sorted(markers, key=lambda m: (local_time(m["timeStamp"]), m["id"]))
    anchors = {}
    if ordered:
        anchors["first_marker"] = local_time(ordered[0]["timeStamp"])
    if link.get("actualStartDate"):
        anchors["reported_start"] = local_time(link["actualStartDate"])
    events = []
    proceedings = []
    reading = None
    for marker in ordered:
        if uuid(marker.get("nomadAssetUuid")) != asset:
            raise ValueError("marker asset mismatch")
        key = f"mtleg:marker:{asset}:{marker['id']}"
        label = marker.get("text") or ""
        kind = classify(label)
        if floor and kind != "marker":
            reading = kind if kind.endswith("_reading") else None
        ids = sorted({p["billId"] for p in marker.get("billCuePoints") or [] if p.get("billId")})
        refs = (
            [{"session_id": meeting["session_id"], "bill_id": bill} for bill in ids]
            if meeting["session_id"]
            else []
        )
        if kind == "marker" and refs:
            kind = (reading or "floor_business") if floor else "committee_bill"
        at = local_time(marker["timeStamp"])
        evidence = [f"link:{link['id']}", f"marker_sha256:{fingerprint(marker)}"]
        offsets = []
        for method, base in anchors.items():
            ms = (at - base) // timedelta(milliseconds=1)
            flags = []
            if ms < 0 or (duration and ms >= duration):
                flags.append("out_of_bounds")
            offsets.append(
                {"method": method, "offset_ms": ms, "evidence": [base.isoformat(), *flags]}
            )
        if len({v["offset_ms"] for v in offsets}) > 1:
            evidence.append("anchors_disagree")
        event = Event.model_validate(
            {
                "event_key": key,
                "recording_key": recording,
                "official_marker_id": marker["id"],
                "raw_wall_time": marker["timeStamp"],
                "type": kind,
                "label": label,
                "bill_refs": refs,
                "candidate_offsets": offsets,
                "alignment_status": "uncertain",
                "evidence": evidence,
            }
        )
        events.append(event.model_dump())
        if revision:
            proceeding = Proceeding.model_validate(
                {
                    "proceeding_key": key + ":occurrence",
                    "meeting_key": meeting["key"],
                    "recording_key": recording,
                    "kind": kind,
                    "bill_refs": refs,
                    "start_ms": None,
                    "end_ms": None,
                    "association_status": "official" if refs else "unknown",
                    "alignment_status": "uncertain",
                    "evidence": [key],
                    "transcript_revision": revision,
                }
            )
            proceedings.append(proceeding.model_dump())
    return events, proceedings


def reconcile(db, root, links, markers):
    by_link: dict[tuple, dict] = defaultdict(dict)
    for row in links:
        for marker in row.get("markers") or []:
            if uuid(marker.get("nomadAssetUuid")) == uuid(row.get("nomadAssetUuid")):
                by_link[row["id"], uuid(row["nomadAssetUuid"])][marker["id"]] = marker
    for row in markers:
        parent = row.get("meetingMediaLink") or {}
        if uuid(row.get("nomadAssetUuid")) and uuid(row.get("nomadAssetUuid")) == uuid(
            parent.get("nomadAssetUuid")
        ):
            by_link[parent["id"], uuid(parent["nomadAssetUuid"])][row["id"]] = {
                k: v for k, v in row.items() if k != "meetingMediaLink"
            }
    results = []
    for link in links:
        asset = uuid(link.get("nomadAssetUuid"))
        if not asset:
            continue
        matches = db.execute(
            """SELECT m.* FROM meetings m JOIN meeting_asset_links l
          ON l.meeting=m.key WHERE l.link_id=? AND l.asset=?""",
            (link["id"], asset),
        ).fetchall()
        if len(matches) != 1:
            continue
        meeting = matches[0]
        if link.get(KINDS[meeting["kind"]] + "MeetingId") != meeting["meeting_id"]:
            continue
        if (
            meeting["status"] in ("canceled", "cancelled", "excluded")
            or db.execute(
                "SELECT 1 FROM stream_items WHERE id=? AND state='excluded'", (asset,)
            ).fetchone()
        ):
            continue
        revisions = db.execute(
            """SELECT revision FROM transcript_revisions WHERE asset=?
            AND caption_status='complete' ORDER BY created_at DESC LIMIT 1""",
            (asset,),
        ).fetchone()
        revision = revisions[0] if revisions else None
        duration = None
        if revision:
            path = revision_dir(root, asset, revision) / "transcript.json"
            duration = json.loads(path.read_bytes())["duration_ms"]
        selected = list(by_link[link["id"], asset].values())
        events, proceedings = derive(meeting, link, selected, revision, duration)
        payload = {
            "meeting_key": meeting["key"],
            "link_id": link["id"],
            "asset": asset,
            "transcript_revision": revision,
            "timezone": "America/Denver",
            "reported_start": link.get("actualStartDate"),
            "reported_end": link.get("actualEndDate"),
            "events": events,
            "proceedings": proceedings,
        }
        key = fingerprint(payload)
        folder = root / "recordings" / asset / "events" / str(link["id"])
        path = folder / (key + ".json")
        if not path.exists():
            write(path, canonical(payload).encode())
        write(
            folder / "current.json", canonical({"revision": key, "markers": len(events)}).encode()
        )
        # Snapshot marker evidence independently of either transcript source.
        marker_key = fingerprint(events)
        identity = (meeting["key"], link["id"], asset, marker_key)
        with db:
            db.execute(
                "INSERT OR IGNORE INTO marker_snapshots VALUES(?,?,?,?,?)",
                (*identity, canonical(events)),
            )
            db.execute("INSERT OR REPLACE INTO marker_heads VALUES(?,?,?,?)", identity)
        results.append(payload)
    return results


def historical(db, settings, bundle):
    if settings.environment != "fixtures" or bundle.suffix != ".zip":
        raise ValueError("use a collector ZIP in fixtures")
    links: list[dict] = []
    markers: list[dict] = []
    pages: dict[tuple, set[int]] = defaultdict(set)
    for r in captures(bundle, labels={"meetingMediaLinks", "indexMarkers"}):
        if r["status"] != 200 or not r["data"]:
            raise ValueError("incomplete event capture")
        data = r["data"]
        if not r["body"].get("standingCommitteeMeetingIds") and not r["body"].get(
            "meetingMediaLinkStandingCommitteeMeetingIds"
        ):
            continue
        key = (r["label"], canonical(r["body"]), data["totalPages"])
        pages[key].add(data["number"])
        (links if r["label"] == "meetingMediaLinks" else markers).extend(data["content"])
    if not pages or any(seen != set(range(key[2])) for key, seen in pages.items() if key[2]):
        raise ValueError("missing event pages")
    return reconcile(db, settings.root, links, markers)
