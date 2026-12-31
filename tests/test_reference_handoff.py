import json
from pathlib import Path

import jsonschema
import pytest

from meeting_media import references
from meeting_media.config import Settings
from meeting_media.hearing import bind_hearing
from meeting_media.store import canonical, connect, digest

ROOT = Path("src/meeting_media")
FIX = Path("tests/fixtures/reference-v1")
SCHEMA = json.loads((FIX / "reference-v1.schema.json").read_bytes())
INVALID = json.loads((FIX / "invalid.json").read_bytes())


@pytest.fixture
def env(tmp_path):
    db = connect(tmp_path)
    settings = Settings.read(Path("config/fixtures.toml"))
    pin = references.sync(db, settings, 3, ROOT)
    pair = references.snapshot(db, pin)
    yield db, settings, pair
    db.close()


def mirror(path, pair, session, changed):
    base = path / f"reference/v1/sessions/{session}"
    for k in ("roster", "bills"):
        raw = canonical(pair[k]).encode()
        sha = digest(raw)
        if k in changed:
            pair["manifest"][k]["sha256"] = sha
        (base / k).mkdir(parents=True)
        (base / k / (sha + ".json")).write_bytes(raw)
    (base / "latest.json").write_text(canonical(pair["manifest"]))


def test_shared_schema(env):
    _, _, pair = env
    jsonschema.Draft7Validator.check_schema(SCHEMA)
    for k in ("manifest", "roster", "bills"):
        jsonschema.validate(pair[k], SCHEMA)


@pytest.mark.parametrize("case", INVALID)
def test_tracker_invalid_pairs(env, tmp_path, case):
    db, settings, pair = env
    path = case["path"]
    target = pair
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = case["value"]
    mirror(tmp_path, pair, 3, [path[0]])
    with pytest.raises(ValueError):
        references.sync(db, settings, 3, tmp_path)
    assert db.execute("SELECT current FROM reference_sync").fetchone()[0] == pair["id"]


def test_meeting_supplement(env, tmp_path):
    db, settings, pair = env
    m = pair["manifest"]
    m.update(session_id=2, session_ordinal=20251, legislature_id=2, legislature_ordinal=69)
    r = pair["roster"]
    r.update(session_id=2, legislature_id=2)
    r["committees"][0].update(code="JUH", id=11)
    for k in ("memberships", "staff_memberships"):
        r[k][0]["committee_id"] = 11
    pair["bills"]["session_id"] = 2
    bill = pair["bills"]["bills"][0]
    bill.update(id=2127, number=121)
    mirror(tmp_path, pair, 2, ["bills", "roster"])
    pin = references.sync(db, settings, 2, tmp_path)
    record = {k: r[k] for k in ("staff", "staff_memberships", "memberships", "legislators")}
    record.update(
        manifest=m,
        bill=bill,
        committee=r["committees"][0],
        committee_id=11,
        meeting_id=97,
        time="2025-01-10T08:00:00",
        session_id=2,
        hearing_id=154,
        date_coverage="observed only",
    )
    src = {
        "asset": "fixture",
        "revision": "saved",
        "environment": "benchmark",
        "meeting": {"key": "mtleg:standing:session-2:97", "day": "2025-01-10", "code": "JUH"},
        "origin": 125000,
        "duration_ms": 11998000,
    }
    path = tmp_path / "meeting.json"
    path.write_text(canonical(record))
    section = bind_hearing(db, src, pin, path)["sections"][0]
    assert section["end_ms"] == 12123000 and section["alignment"] == "estimated"
    for change in (
        {"meeting_id": 98},
        {"memberships": []},
        {"bill": bill | {"number": 122}},
        {"manifest": {}},
    ):
        path.write_text(canonical(record | change))
        with pytest.raises(ValueError):
            bind_hearing(db, src, pin, path)
