import asyncio
import json
from datetime import date
from pathlib import Path
from zipfile import ZipFile

import httpx
import jsonschema
import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from meeting_media.cli import app
from meeting_media.client import Client, SourceError
from meeting_media.config import Settings
from meeting_media.models import Coverage, Meeting, schemas
from meeting_media.montana import catalog, observe_item
from meeting_media.replay import captures, replay, sanitize
from meeting_media.store import Queue, connect

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/metadata.jsonl"
ROWS = list(captures(FIXTURE))
ITEM = ROWS[6]["data"]["itemId"]
ASSET = ROWS[12]["data"]["video"]["assetId"]
REV = "2026-12-15/1"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    s = Settings.read(ROOT / "config/fixtures.toml").model_copy(update={"interval_seconds": 0})
    db = connect(s.root)
    yield s, db
    db.close()


def test_capture(setup):
    s, db = setup
    assert ITEM in catalog(ROWS[5]["data"])
    for _ in range(2):
        assert replay(db, s, FIXTURE) == 15
    assert db.execute("select count(*) from source_observations").fetchone()[0] == 15
    assert [
        r[0]
        for r in db.execute(
            "select state from source_observations where target=? order by id", (ITEM,)
        )
    ] == ["live", "end_candidate", "archive_pending", "archive_listed"]
    row = db.execute("select * from stream_items where id=?", (ITEM,)).fetchone()
    assert row["asset"] == ASSET and row["end_candidate"]
    assert (
        db.execute(
            "select count(*) from meeting_asset_links where meeting like '%:1514'"
        ).fetchone()[0]
        == 2
    )
    assert (
        db.execute("select state from stream_items where title like '%Sound Test%'").fetchone()[0]
        == "excluded"
    )
    assert db.execute("select status from meetings where meeting_id=88").fetchone()[0] == "canceled"
    assert [
        tuple(r)
        for r in db.execute(
            """select meeting_id,session_id,legislature_id from meetings
    join meeting_asset_links on key=meeting where asset=?""",
            (ASSET,),
        )
    ] == [(101, None, 2)]
    assert db.execute("select day from meetings where meeting_id=100").fetchone()[0] == "2026-12-16"
    replacement = ROWS[12]["data"] | {"video": {"assetId": ROWS[3]["data"]["itemId"]}}
    observe_item(db, replacement, "2027-01-01")
    assert db.execute("select count(*) from item_assets where item=?", (ITEM,)).fetchone()[0] == 2


def run_worker(setup, handler):
    s, db = setup

    async def work():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            await Client(http, s, Queue(db)).drain("worker")

    asyncio.run(work())


def test_discover(setup):
    _s, db = setup
    calls = []

    def handler(request):
        path = request.url.path
        calls.append(path)
        if path.endswith("standingCommitteeMeetings/search"):
            assert json.loads(request.content)["sessionIds"] == [3]
            return httpx.Response(200, json={"content": [], "last": True})
        if path.endswith("nonStandingCommitteeMeetings/search"):
            return httpx.Response(200, json=ROWS[7]["data"])
        if path.endswith("meetingMediaLinks/search"):
            assert json.loads(request.content) == {"nonStandingCommitteeMeetingIds": [88, 101]}
            return httpx.Response(200, json=ROWS[8]["data"])
        if path.endswith("config"):
            return httpx.Response(200, json=ROWS[4]["data"])
        if "/group/" in path:
            return httpx.Response(200, json=ROWS[5]["data"])
        assert path.endswith(ITEM)
        return httpx.Response(200, json=ROWS[6]["data"])

    with db:
        Queue(db).add("discover", "2026-12-15", REV, {})
    run_worker(setup, handler)
    assert len(calls) == 6
    assert db.execute("select count(*) from jobs where state='done'").fetchone()[0] == 2
    assert db.execute("select meeting from candidates").fetchone()[0].endswith(":101")


@pytest.mark.parametrize("status", [200, 204, 302, 403, 404, 429, 500, 0])
def test_failed_request_does_not_end_live(setup, status):
    _s, db = setup
    with db:
        observe_item(db, ROWS[6]["data"], "2020-01-01")
        Queue(db).add("inspect_recording", ITEM, REV, {})

    def handler(request):
        if not status:
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(status, content=b"{", headers={"Retry-After": "60"})

    run_worker(setup, handler)
    assert db.execute("select state from stream_items").fetchone()[0] == "live"
    job = db.execute("select * from jobs").fetchone()
    assert job["state"] == "queued"
    if status == 429:
        assert job["available_at"] - job["created"] >= 60


@pytest.mark.parametrize("repeat", [False, True])
def test_pages(setup, repeat):
    s, db = setup
    q = Queue(db)
    with db:
        q.add("discover", "day", REV, {})

    def handler(request):
        page = int(request.url.params["offset"])
        return httpx.Response(
            200, json={"content": [{"id": 1 if repeat else page}], "last": page == 1}
        )

    async def search():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
            return await Client(http, s, q).search(q.claim("a"), "media/v1/meetingMediaLinks", {})

    if repeat:
        with pytest.raises(SourceError, match="repeated_page"):
            asyncio.run(search())
    else:
        assert len(asyncio.run(search())) == 2


def test_restart(setup):
    s, db = setup
    now = 10
    q = Queue(db, 2, lambda: now)
    with db:
        for _ in range(2):
            q.add("discover", "day", REV, {})
    job = q.claim("a", 5)
    q.heartbeat(job, 10)
    db.close()
    now = 16
    q = Queue(connect(s.root), 2, lambda: now)
    assert not q.claim("b")
    now = 21
    second = q.claim("b")
    assert second["id"] == job["id"]
    with pytest.raises(RuntimeError):
        q.finish(job)
    q.finish(second, "network")
    assert not q.claim("b")
    assert q.retry(job["id"])
    q.finish(q.claim("c"))
    assert not q.claim("c")


def test_scope(setup):
    s, db = setup
    prod = Settings.read(ROOT / "config/production.toml")
    assert prod.root != s.root
    with pytest.raises(ValueError):
        replay(db, prod, FIXTURE)
    with pytest.raises(ValidationError):
        Settings.model_validate(prod.model_dump() | {"session_id": 2})
    for session, day in [(2, date(2025, 2, 18)), (3, date(2025, 2, 18)), (2, date(2027, 1, 1))]:
        with pytest.raises(ValueError):
            prod.check(day, session)
    args = ["--config", str(ROOT / "config/fixtures.toml")]
    assert CliRunner().invoke(app, args + ["discover", "--from", "2026-12-15"]).exit_code != 0
    assert CliRunner().invoke(app, args + ["replay", "--bundle", str(FIXTURE)]).exit_code == 0


@pytest.mark.parametrize("path", ["../secret", "/absolute", "blobs/" + "a" * 64 + ".json"])
def test_unsafe_zip(tmp_path, path):
    archive = tmp_path / "bad.zip"
    with ZipFile(archive, "w") as z:
        z.writestr(
            "history/observations.jsonl",
            json.dumps({"kind": "http", "label": "item", "blob": path}),
        )
        z.writestr("history/" + path, "{}")
    with pytest.raises(ValueError):
        list(captures(archive))


def test_sanitize():
    assert sanitize(
        {"headers": {"Authorization": "xyz"}, "data": ["https://host/path?sig=secret", "x@y.com"]}
    ) == {"data": ["https://host/path", "[redacted]"]}


def test_schemas():
    for name, schema in schemas().items():
        assert json.loads((ROOT / f"schemas/{name}.json").read_text()) == schema
        jsonschema.Draft202012Validator.check_schema(schema)
    with pytest.raises(ValidationError):
        Coverage(
            expected_segments=2,
            downloaded_segments=1,
            parsed_segments=1,
            failed_segments=1,
            caption_status="complete",
            gaps=[],
            note="",
        )
    meeting = Meeting(
        meeting_key="example",
        source="mtleg",
        coverage="2027",
        upstream={"meeting_id": 101, "session_id": None, "legislature_id": 2},
        committee_code="IBC-A",
        title="Example",
        meeting_kind="nonstanding",
        scheduled_at=None,
        recordings=[],
        updated_at="2026-12-15T10:00:00-07:00",
        status="scheduled",
    )
    jsonschema.validate(meeting.model_dump(mode="json"), schemas()["Meeting"])


@pytest.mark.parametrize("value", ["TBD", "", None, " ", "not-an-id"])
def test_no_placeholder_lookup(setup, value):
    _s, db = setup
    with db:
        Queue(db).add("inspect_recording", value, REV, {})
    run_worker(setup, lambda request: pytest.fail("unexpected lookup"))
    assert db.execute("select last_error from jobs").fetchone()[0] == "invalid_id"


def test_slug_fallback(setup):
    _s, db = setup
    calls = []
    slug = ROWS[6]["data"]["slug"]

    def handler(request):
        calls.append(request.url.path.split("/")[-1])
        if len(calls) == 1:
            return httpx.Response(204)
        return httpx.Response(200, json=ROWS[6]["data"])

    with db:
        Queue(db).add("inspect_recording", ITEM, REV, {"slug": slug})
    run_worker(setup, handler)
    assert calls == [ITEM, slug]
    assert db.execute("SELECT state FROM stream_items").fetchone()[0] == "live"


def test_valid_zip(setup, tmp_path):
    import hashlib

    s, db = setup
    path = tmp_path / "collector.zip"
    raw = json.dumps(ROWS[6]["data"] | {"headers": {"Cookie": "sensitive"}}).encode()
    blob = "blobs/" + hashlib.sha256(raw).hexdigest() + ".json"
    row = ROWS[6] | {
        "kind": "http",
        "blob": blob,
        "observed_at_utc": ROWS[6]["observed"],
        "url": ROWS[6]["url"] + "?sig=sensitive",
    }
    with ZipFile(path, "w") as z:
        z.writestr("live/observations.jsonl", json.dumps(row))
        z.writestr("live/" + blob, raw)
    assert replay(db, s, path) == 1
    observation = db.execute("SELECT * FROM source_observations").fetchone()
    assert "sensitive" not in observation["url"]
    assert "sensitive" not in (s.root / "blobs" / observation["hash"]).read_text()


def test_official_refresh(setup):
    s, db = setup

    def handler(request):
        if "indexMarkers" in request.url.path:
            assert json.loads(request.content) == {
                "meetingMediaLinkNonStandingCommitteeMeetingIds": [88, 101]
            }
            return httpx.Response(200, json={"last": True, "content": []})
        return httpx.Response(200, json=ROWS[7 if "committees" in request.url.path else 11]["data"])

    with db:
        Queue(db).add("reconcile_events", "day", REV, {"kind": "nonstanding"})
    run_worker(setup, handler)
    path = s.root / "recordings" / ASSET / "events/5346/current.json"
    assert json.loads(path.read_bytes())["markers"] == 0


def test_delayed_marker_revision_and_duplicate_source(setup):
    from meeting_media.events import reconcile

    s, db = setup
    replay(db, s, FIXTURE)
    link = ROWS[11]["data"]["content"][0]
    folder = s.root / "recordings" / ASSET / "events/5346"
    reconcile(db, s.root, [link], [])
    before = (folder / "current.json").read_bytes()
    marker = {
        "id": 5,
        "text": "Recess",
        "timeStamp": "2026-12-15T12:00:00",
        "nomadAssetUuid": ASSET,
    }
    links = [link | {"markers": [marker]}]
    rows = [marker | {"meetingMediaLink": link}]
    output = reconcile(db, s.root, links, rows)
    assert len(output[0]["events"]) == 1
    assert before != (folder / "current.json").read_bytes()
    assert reconcile(db, s.root, links, rows) == output
    assert len(list(folder.glob("*.json"))) == 3
