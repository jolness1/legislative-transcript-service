"""Bind Tracker's private Judiciary supplement to the selected historical clip."""

from pathlib import Path

from .ingest import fingerprint
from .references import parse, require, snapshot
from .store import digest


def bind_hearing(db, source, pin, path):
    require(
        pin
        and source["environment"] == "benchmark"
        and source["meeting"]["key"] == "mtleg:standing:session-2:97"
        and source["meeting"]["code"] == "JUH"
        and source["origin"] == 125000
        and source["duration_ms"] == 11998000,
        "requires pinned Judiciary hearing",
    )
    pair = snapshot(db, pin)
    raw = Path(path).read_bytes()
    record = parse(raw)
    require(
        record["manifest"] == pair["manifest"]
        and record["session_id"] == 2
        and record["meeting_id"] == 97
        and record["hearing_id"] == 154
        and record["time"].split("T")[0] == source["meeting"]["day"]
        and record["date_coverage"] == "observed only",
        "wrong meeting or manifest",
    )
    committee = record["committee"]
    bill = record["bill"]
    roster = pair["roster"]
    require(
        committee in roster["committees"]
        and committee["id"] == record["committee_id"] == 11
        and committee["code"] == "JUH"
        and committee["kind"] == "standing"
        and bill in pair["bills"]["bills"]
        and (bill["id"], bill["type"], bill["number"]) == (2127, "HB", 121),
        "wrong committee or bill",
    )
    staff_ids = set()
    for table in ("memberships", "staff_memberships", "legislators", "staff"):
        rows = roster[table]
        if table.endswith("memberships"):
            rows = [r for r in rows if r["kind"] == "standing" and r["committee_id"] == 11]
            if table == "staff_memberships":
                staff_ids = {r["staff_id"] for r in rows}
        elif table == "staff":
            rows = [r for r in rows if r["id"] in staff_ids]
        require(
            sorted(rows, key=lambda r: r["id"]) == sorted(record[table], key=lambda r: r["id"]),
            "meeting roster differs from pinned snapshot",
        )
    section = {
        "id": "hearing-154",
        "kind": "committee_bill",
        "label": "HB 121",
        "bills": [{"session_id": 2, "bill_id": 2127}],
        "start_ms": source["origin"],
        "end_ms": source["origin"] + source["duration_ms"],
        "alignment": "estimated",
        "bounds_source": "owner-selected clip",
        "hearing_id": 154,
        "committee_id": 11,
    }
    return source | {
        "sections": [section],
        "meeting_digest": digest(raw),
        "context_revision": fingerprint(
            [source["asset"], source["revision"], pin, digest(raw), section]
        ),
    }
