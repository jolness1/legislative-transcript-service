from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from meeting_media import canonical as pipeline
from meeting_media.api import application
from meeting_media.config import Settings
from meeting_media.demo import (
    ASSET,
    AT,
    BASE,
    DAY,
    ITEM,
    KEY,
    PATH,
    manifest,
    reconcile,
    result,
    schedule,
)
from meeting_media.store import connect


@pytest.fixture
def env(tmp_path, monkeypatch):
    s = Settings.read(Path("config/fixtures.toml"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ELEVENLABS_API_KEY", "fake")
    db = connect(s.root)
    schedule(db, s)
    client = httpx.Client(
        transport=httpx.WSGITransport(app=application(s, "fixture")),
        base_url="http://test",
        headers={"Authorization": "Bearer fixture"},
    )
    yield db, s, client
    client.close()
    db.close()


def submit(db, s, handler):
    return pipeline.run_one(db, s, ASSET, Decimal(1), True, httpx.MockTransport(handler))[
        "revision"
    ]


def ready(db, s):
    pipeline.register(db, s, ASSET, manifest(s))
    return submit(db, s, lambda r: httpx.Response(200, json=result()))


def test_transcript_and_compact(env):
    db, s, client = env
    calls = []

    def handler(r):
        calls.append(r)
        assert r.url.host == "api.elevenlabs.io" and b"scribe_v3" in r.content
        return httpx.Response(200, json=result())

    assert client.get(PATH).status_code == 409
    pipeline.register(db, s, ASSET, manifest(s))
    rev = submit(db, s, handler)
    assert submit(db, s, handler) == rev and len(calls) == 1
    row = client.get("/v1/meetings?date=" + DAY).json()["meetings"][0]
    assert row == client.get("/v1/meetings/" + KEY).json()["meetings"][0]
    assert row["recordings"][0]["revision"] == rev
    assert row["recordings"][0]["item_uuid"] == ITEM
    resp = client.get(PATH)
    assert (
        resp.status_code == 200
        and "private-provider-id" not in resp.text
        and "speaker_7" not in resp.text
    )
    doc = resp.json()
    assert doc["public"] is False and doc["source_kind"] == "asr_audio"
    assert doc["timeline_status"] == "estimated" and doc["speech_coverage"] == "unverified"
    assert [t["speaker"] for t in doc["turns"]] == [1, 2, 1, None]
    assert doc["turns"][1]["display_text"] == "Senate Bill 208."
    assert all(s["name"] is None for s in doc["speakers"])
    assert client.get(PATH, headers={"If-None-Match": resp.headers["etag"]}).status_code == 304
    page = client.get(PATH, params={"limit": 2, "format": "compact"}).json()
    assert page["turns"] == [[1, 1, "Opening."], [2, 2, "Senate Bill two oh eight."]]
    last = client.get(
        PATH, params={"revision": rev, "after": page["next_after"], "format": "compact"}
    ).json()
    assert last["next_after"] is None
    assert page["turns"] + last["turns"] == [
        [r["id"], r["speaker"], r["text"]] for r in doc["turns"]
    ]
    assert client.get(BASE + "/sections").json()["sections"] == []


def test_late_repeated_markers_and_stale_context(env):
    db, s, client = env
    rev = ready(db, s)
    reconcile(db, s)
    hits = client.get("/v1/bills/3/12345").json()["occurrences"]
    assert [r["id"] for r in hits] == ["17-2", "17-4"]
    assert client.get("/v1/bills/3/208").json()["occurrences"] == []
    params = {"section": "17-2", "context_revision": hits[0]["context_revision"], "revision": rev}
    assert [t["id"] for t in client.get(PATH, params=params).json()["turns"]] == [2, 3]
    assert client.get(PATH, params=params | {"format": "compact"}).json()["boundary_ids"] == [2, 3]
    reconcile(db, s, third=42)
    assert client.get(PATH, params=params).status_code == 409
    assert client.get(PATH).json()["revision"] == rev
    reconcile(db, s, opening=False)
    nav = client.get(BASE + "/sections").json()
    assert nav["sections"][1]["start_ms"] is None
    assert (
        client.get(PATH, params=params | {"context_revision": nav["context_revision"]}).json()[
            "error"
        ]
        == "unresolved_bounds"
    )


def test_guardrails(env):
    db, s, client = env
    assert client.post(PATH).status_code == 405
    assert client.get(PATH, headers={"Authorization": "wrong"}).status_code == 401
    for query in (
        "limit=0",
        "after=1",
        "limit=900",
        "format=xml",
        "after=2&after=3",
        "section=17-1",
        "revision=../",
    ):
        assert client.get(PATH + "?" + query).status_code == 400
    with db:
        db.execute(
            "INSERT INTO transcript_revisions VALUES(?,?,?,?,?,?,?,?)",
            (ASSET, "caption", AT, "complete", "verified", 1, 2, "hash"),
        )
    assert client.get(PATH).status_code == 409
    pipeline.register(db, s, ASSET, manifest(s))
    with pytest.raises(ValueError, match="fixtures"):
        pipeline.run_one(db, s, ASSET, Decimal(1), True)
    with pytest.raises(ValueError, match="partial"):
        submit(db, s, lambda r: httpx.Response(200, json={"words": []}))
    assert client.get(PATH).status_code == 409
    with db:
        db.execute("UPDATE meetings SET coverage='historical',session_id=2")
    assert client.get(PATH).status_code == 404
    assert client.get("/v1/meetings/" + KEY).status_code == 404
    with pytest.raises(ValueError):
        pipeline.prepared(db, s, ASSET)


def test_integrity_and_pinned_versions(env):
    db, s, client = env
    old = ready(db, s)
    pipeline.register(db, s, ASSET, manifest(s, b"new"))
    assert client.get(PATH).status_code == 409
    new = submit(db, s, lambda r: httpx.Response(200, json=result()))
    assert new != old and client.get(PATH + "?revision=" + old).json()["revision"] == old
    with db:
        db.execute("UPDATE asr_revisions SET document='{}' WHERE revision=?", (new,))
    assert client.get(PATH).status_code == 503
    with db:
        db.execute("UPDATE meetings SET status='cancelled'")
    assert client.get(PATH + "?revision=" + old).status_code == 404


def test_demo_and_openapi(tmp_path):
    import json

    import jsonschema

    from meeting_media.demo import example
    from meeting_media.openapi import contract

    spec = contract()
    assert spec == json.loads(Path("docs/openapi.json").read_bytes())
    settings = example(tmp_path / "isolated", reviewed=True)
    api = application(settings, "demo")
    with httpx.Client(
        transport=httpx.WSGITransport(app=api),
        base_url="http://test",
        headers={"Authorization": "Bearer demo"},
    ) as c:
        for route, endpoint in [
            ("/v1/meetings", "/v1/meetings?date=" + DAY),
            ("/v1/meetings/{meeting_key}", "/v1/meetings/" + KEY),
            ("/v1/recordings/{asset_uuid}/analysis", BASE + "/analysis"),
            ("/v1/recordings/{asset_uuid}/transcript", PATH),
            ("/v1/recordings/{asset_uuid}/transcript", PATH + "?format=compact"),
            ("/v1/recordings/{asset_uuid}/transcript", PATH + "?attribution=reviewed"),
            ("/v1/recordings/{asset_uuid}/sections", BASE + "/sections"),
            ("/v1/bills/{session_id}/{bill_id}", "/v1/bills/3/12345"),
        ]:
            schema = spec["paths"][route]["get"]["responses"]["200"]["content"]["application/json"][
                "schema"
            ]
            response = c.get(endpoint)
            assert response.status_code == 200
            jsonschema.Draft202012Validator(schema | {"components": spec["components"]}).validate(
                response.json()
            )


def test_asr_summary_refs(env):
    import json

    from meeting_media.summaries import Reply, audio_window, summarize
    from meeting_media.tracker import load

    db, s, _ = env
    revision = ready(db, s)
    doc = load(db, s, ASSET)[3]
    window = audio_window(doc, revision, 2, 3)
    assert window.cues[0].source_refs[0].blob_sha256 == doc.asr.normalized_hash

    class Offline:
        def generate(self, instructions, context):
            assert json.loads(context)["cues"] == [
                ["2", "2", "Senate Bill two oh eight."],
                ["3", "1", "No."],
            ]
            return Reply(
                model="fixture",
                output=json.dumps(
                    {
                        "claims": [{"kind": "argument", "text": "Example", "cue_ids": ["2"]}],
                        "uncertainties": [],
                    }
                ),
            )

    summary, _ = summarize(window, Offline())
    assert summary.transcript_revision == revision
    assert summary.review_status == "not_reviewed" and summary.claims[0].cue_ids == ["2"]
    with pytest.raises(ValueError):
        audio_window(doc, "wrong")


def test_zero_width_first_word_and_nonmatching_text(env):
    db, s, client = env
    pipeline.register(db, s, ASSET, manifest(s))
    data = result()
    data["words"][0]["end"] = 0
    submit(db, s, lambda r: httpx.Response(200, json=data))
    assert client.get(PATH).json()["turns"][0]["end_ms"] == 1
    pipeline.register(db, s, ASSET, manifest(s, b"changed"))
    data["text"] = "Missing from timed words."
    with pytest.raises(ValueError, match="untimed"):
        submit(db, s, lambda r: httpx.Response(200, json=data))
    assert client.get(PATH).status_code == 409


def test_canonical_archive_capture(env):
    import asyncio
    import json

    from meeting_media.audio import command

    db, s, client = env
    base = "https://streaming-content.legmt.gov/pmc/fixture/"

    class Offline:
        async def request(self, url, body):
            return json.dumps(
                {
                    "itemId": ITEM,
                    "title": "Judiciary",
                    "video": {"assetId": ASSET, "fullHlsUrl": base + "vod"},
                }
            )

        async def __call__(self, url):
            if url == base + "vod":
                return b"#EXTM3U\n#EXTINF:2,\n1.ts\n#EXT-X-ENDLIST\n"
            assert url == base + "1.ts"
            return command(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=500:sample_rate=48000",
                    "-t",
                    "2",
                    "-c:a",
                    "aac",
                    "-f",
                    "mpegts",
                    "pipe:1",
                ]
            )

    meeting = pipeline.selection(db, s, ASSET)
    m = asyncio.run(pipeline.fetch_archive(s, meeting, ASSET, Offline(), lambda x: None))
    pipeline.register(db, s, ASSET, m)
    data = result()
    data.update(audio_duration_secs=m["duration_ms"] / 1000, words=data["words"][:1])
    submit(db, s, lambda r: httpx.Response(200, json=data))
    assert client.get(PATH).json()["turns"][0]["text"] == "Opening."


def test_existing_caption_database_migration(tmp_path):
    import sqlite3

    from meeting_media import store

    with sqlite3.connect(tmp_path / "media.sqlite") as db:
        for name in ("001.sql", "002.sql"):
            db.executescript(Path(store.__file__).with_name(name).read_text())
        db.execute("INSERT INTO media_assets VALUES(?)", (ASSET,))
        db.execute(
            "INSERT INTO transcript_revisions VALUES(?,?,?,?,?,?,?,?)",
            (ASSET, "caption", AT, "complete", "verified", 1, 2, "hash"),
        )
    upgraded = connect(tmp_path)
    assert upgraded.execute("PRAGMA user_version").fetchone()[0] == 5
    assert upgraded.execute("SELECT revision FROM transcript_revisions").fetchone()[0] == "caption"
    assert not upgraded.execute("SELECT * FROM canonical_heads").fetchall()
    upgraded.close()


def test_refuses_duplicate_or_over_budget_submission(env):
    db, s, client = env
    pipeline.register(db, s, ASSET, manifest(s))
    calls = []

    def ambiguous(request):
        calls.append(request)
        assert (
            client.get("/v1/meetings/" + KEY).json()["meetings"][0]["recordings"][0]["state"]
            == "processing"
        )
        raise httpx.ReadTimeout("fixture")

    with pytest.raises(ValueError, match="budget"):
        pipeline.run_one(db, s, ASSET, Decimal(0), True, httpx.MockTransport(ambiguous))
    assert not calls
    for _ in range(2):
        with pytest.raises(ValueError, match="uncertain"):
            submit(db, s, ambiguous)
    assert len(calls) == 1 and client.get(PATH).status_code == 409
    assert (
        client.get("/v1/meetings/" + KEY).json()["meetings"][0]["recordings"][0]["state"]
        == "needs_review"
    )


def test_reviewed_paging_and_correction(env):
    import json
    import sqlite3
    from contextlib import closing

    from meeting_media import assignments
    from meeting_media.demo import reviewed_example

    db, s, c = env
    revision = ready(db, s)
    reconcile(db, s)

    def originals():
        with closing(sqlite3.connect(s.root / "asr/jobs.sqlite")) as ledger:
            return (
                c.get(PATH).content,
                c.get(PATH + "?format=compact").content,
                db.execute("SELECT document FROM asr_revisions").fetchone()[0],
                list(ledger.execute("SELECT * FROM trials")),
                [p.read_bytes() for p in (s.root / "audio" / ASSET).glob("*.m4a")],
            )

    before = originals()
    params = {"attribution": "reviewed", "limit": 2}
    base = c.get(PATH, params=params)
    baseline = base.json()["attribution_revision"]
    assert all(x["legislator_id"] is None for x in base.json()["speakers"])
    run, first = reviewed_example(db, s)
    old = c.get(PATH, params=params, headers={"If-None-Match": base.headers["etag"]})
    assert old.status_code == 200 and old.json()["attribution_revision"] == first
    assert old.json()["speakers"][1] == {
        "id": 2,
        "name": "Alex Example",
        "attribution_status": "verified",
        "legislator_id": 101,
        "role": "representative",
        "district": "HD 39",
    }
    assert old.json()["public"] is False and old.json()["editorial_status"] == "unreviewed"
    assert (
        old.headers["vary"] == "Authorization"
        and old.headers["cache-control"] == "private, no-cache"
    )
    headers = {"If-None-Match": old.headers["etag"]}
    assert c.get(PATH, params=params, headers=headers).status_code == 304
    assert (
        c.get(PATH, params=params, headers=headers | {"Authorization": "Bearer wrong"}).status_code
        == 401
    )
    more = params | {"revision": revision, "after": 2}
    for q in [
        more,
        {"attribution": "off"},
        {"attribution_revision": first},
        params | {"format": "compact"},
        params | {"attribution_revision": "bad"},
    ]:
        assert c.get(PATH, params=q).status_code == 400

    def page(pin):
        return c.get(PATH, params=more | {"attribution_revision": pin})

    assert page(baseline).json()["speakers"] == base.json()["speakers"]
    assert page("0" * 64).json() == {"error": "attribution_changed"}
    change = {
        "run": run,
        "version": 1,
        "previous": 1,
        "reviewer": "editor",
        "seconds": 10,
        "edits": [
            {
                "action": "split",
                "turns": [3],
                "identity": "legislator:3:101",
                "reason": "correct turn",
            },
            {
                "action": "correct",
                "turns": [2],
                "local_name": "Private visitor",
                "reason": "private",
            },
        ],
    }
    assignments.submit(db, json.dumps(change))
    second = assignments.activate(db, run, 2)
    now = c.get(PATH, params=params, headers=headers)
    assert now.status_code == 200 and now.json()["attribution_revision"] == second != first
    assert "Private visitor" not in now.text and "witness" not in now.text
    assert page(first).json()["turns"][0]["speaker"] == 1
    assert page(second).json()["turns"][0]["speaker"] == 3
    assert page(second).json()["speakers"] == now.json()["speakers"]
    assert originals() == before
    assert assignments.activate(db, run, 1) == first
    assert c.get(PATH, params=params, headers=headers).status_code == 304
    assignments.revoke(db, first, "incorrect")
    assert page(first).status_code == 409 and page(first).json()["error"] == "attribution_changed"
    assert c.get(PATH, params=params).json()["attribution_revision"] == baseline
    assignments.activate(db, run, 2)
    section = more | {
        "section": "17-2",
        "context_revision": c.get(BASE + "/sections").json()["context_revision"],
        "attribution_revision": second,
    }
    assert c.get(PATH, params=section).json()["turns"][0]["speaker"] == 3
    reconcile(db, s, third=42)
    assert c.get(PATH, params=section).json()["error"] == "context_changed"
    assert page(second).json()["error"] == "attribution_changed"
    assert c.get(PATH, params=params).json()["attribution_revision"] == baseline
    with db:
        db.execute("UPDATE meetings SET status='cancelled'")
    assert page(second).status_code == 404


def test_mapping_scope(env):
    from meeting_media.demo import reviewed_example

    db, s, c = env
    rev = ready(db, s)
    _, pin = reviewed_example(db, s)
    pipeline.register(db, s, ASSET, manifest(s, b"new"))
    new = submit(db, s, lambda r: httpx.Response(200, json=result()))
    params = {"attribution": "reviewed", "attribution_revision": pin}
    assert c.get(PATH, params=params | {"revision": new}).json() == {"error": "attribution_changed"}
    assert c.get(PATH, params=params | {"revision": rev}).status_code == 200
    with db:
        db.execute("UPDATE reference_sync SET current=NULL")
    assert c.get(PATH, params=params | {"revision": rev}).status_code == 409
