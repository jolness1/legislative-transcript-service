import json
from types import SimpleNamespace

import httpx
import pytest

from meeting_media import analysis as an
from meeting_media import assignments
from meeting_media.analysis_cli import Files, selection
from meeting_media.analysis_review import review
from meeting_media.api import application
from meeting_media.demo import ASSET, BASE, example, reconcile, reviewed_example
from meeting_media.store import connect
from meeting_media.summaries import Reply

PATH = BASE + "/analysis"


@pytest.fixture
def env(tmp_path):
    settings = example(tmp_path / "test")
    db = connect(settings.root)
    run = assignments.propose(db, assignments.archive(db, settings, ASSET))
    with httpx.Client(
        transport=httpx.WSGITransport(app=application(settings, "test")),
        base_url="http://local",
        headers={"Authorization": "Bearer test"},
    ) as client:
        yield db, settings, run, client
    db.close()


def provider(req):
    payload = (
        {
            "records": [
                {
                    "anchor": 2,
                    "name": {"text": "Senate", "turns": [2]},
                    "observations": [
                        {"text": "A bill was mentioned.", "kind": "uncertainty", "turns": [2]}
                    ],
                }
            ]
        }
        if req["stage"] == "extract"
        else {"points": [{"kind": "overview", "text": "A bill was mentioned.", "turns": [2]}]}
    )
    return Reply(output=json.dumps(payload), model=req["model"])


def test_windows_coverage_and_overlap():
    plan = {
        "rows": [[i, 1, "abc"] for i in range(1, 18)],
        "bills": [],
        "section": None,
        "sample": False,
        "verified": {},
    }
    chunks = list(an.windows(plan, limit=64))
    assert len(chunks) > 1 and chunks[0]["rows"][-1] in chunks[1]["rows"]
    assert [i for c in chunks for i in range(c["owned"][0], c["owned"][1] + 1)] == list(
        range(1, 18)
    )
    with pytest.raises(ValueError):
        list(an.windows(plan, limit=2))
    assert selection("1,5-7") == {1, 5, 6, 7}
    with pytest.raises(ValueError):
        selection("12-1")


@pytest.mark.parametrize(
    "record",
    [
        {"anchor": 1},
        {"anchor": 1, "name": {"text": "Jan", "turns": [1]}},
        {"anchor": 1, "name": {"text": "Invented", "turns": [1]}},
        {"anchor": 1, "name": {"text": "Jane", "turns": [1, 1]}},
        {
            "anchor": 1,
            "affiliations": [{"organization": "Test Club", "relationship": "role", "turns": [1]}],
        },
        {"anchor": 2, "personal": [2]},
        {"anchor": 1, "personal": [1, 2]},
        {"anchor": 1, "position": {"value": "conditional", "scope": "bill", "turns": [1]}},
        {"anchor": 1, "personal": [1], "legislator_id": 4},
        {"anchor": 1, "personal": [True]},
    ],
)
def test_invalid_extraction(record):
    with pytest.raises(ValueError):
        an.check_records(
            an.Extraction.model_validate({"records": [record]}),
            {"owned": [1, 1], "rows": [[1, 1, "Jane"], [2, 2, "Other"]]},
        )


def test_testimony_relationship_and_scope():
    data = {
        "anchor": 1,
        "name": {"text": "Jane Smith", "turns": [1]},
        "personal": [2],
        "affiliations": [
            {"role": "attorney", "organization": "Test Club", "relationship": "role", "turns": [1]}
        ],
        "position": {
            "value": "conditional",
            "qualification": "Only if revised",
            "scope": "amendment",
            "turns": [2],
        },
    }
    batch = an.Extraction.model_validate({"records": [data]})
    an.check_records(
        batch,
        {
            "owned": [1, 2],
            "rows": [
                [1, 1, "I am Jane Smith, attorney for Test Club."],
                [2, 1, "I speak personally in favor of the amendment only if revised."],
            ],
        },
    )
    for kind, ids in (("action", [1]), ("support", [2]), ("overview", [3]), ("overview", [1, 1])):
        with pytest.raises(ValueError):
            an.check_brief(
                an.Brief.model_validate(
                    {"points": [{"text": "Bad claim", "kind": kind, "turns": ids}]}
                ),
                batch.records,
            )


def test_cached_local_model(env, tmp_path, monkeypatch):
    db, s, run, _ = env
    plan = an.prepare(db, s, run)
    folder = tmp_path / "private"
    assert an.execute(plan, "local", Files(folder)) is None
    calls = []

    def local(args, **kwargs):
        req = json.loads(kwargs["input"])
        calls.append(req["stage"])
        assert args == [str((tmp_path / "model").resolve())]
        assert req["context"].get("records") or req["context"].get("rows")
        return SimpleNamespace(
            stdout=json.dumps(
                {"request_id": req["request_id"], **provider(req).model_dump()}
            ).encode()
        )

    monkeypatch.setattr("subprocess.run", local)
    result = an.execute(plan, "local", Files(folder, tmp_path / "model"))
    assert result == an.execute(plan, "local", Files(folder))
    assert calls == ["extract", "synthesize"]
    assert len(result["audit"]) == 2 and "output_tokens" in result["audit"][0]
    assert an.stage(db, result) == an.stage(db, result)
    result["points"][0]["text"] = "<script>untrusted()</script>"
    assert b"<script>untrusted" not in review(db, s, result, tmp_path / "review.html")
    assert an.execute(plan, "different", Files(folder)) is None


def test_gguf_command(env, tmp_path, monkeypatch):
    db, s, run, _ = env
    calls = []

    def generate(args, **kwargs):
        from pathlib import Path

        assert "--offline" in args and "Opening." not in str(args)
        prompt = Path(args[args.index("--file") + 1]).read_text()
        assert "Opening." in prompt
        calls.append(args)
        return SimpleNamespace(stdout=b'{"records":[]}\n')

    monkeypatch.setattr("subprocess.run", generate)
    body = an.execute(an.prepare(db, s, run), "local", Files(tmp_path, gguf=tmp_path / "test.gguf"))
    assert len(calls) == 1 and not body["points"]
    with pytest.raises(ValueError):
        an.decide(db, s, an.stage(db, body), "owner", "approve")


def test_review_permissions_and_invalidation(env):
    db, s, run, c = env
    plan = an.prepare(db, s, run)
    body = an.execute(plan, "fixture", provider)
    ident = an.stage(db, body)
    assert c.get(PATH).status_code == 404
    assert c.get(PATH, headers={"Authorization": "wrong"}).status_code == 401
    assert c.post(PATH).status_code == 405
    assert c.get(PATH + "?section=17-2").status_code == 400
    with pytest.raises(ValueError):
        an.prepare(db, s, run, sample={2})
    with pytest.raises(ValueError):
        an.decide(db, s, ident, " ", "approve")
    an.decide(db, s, ident, "test", "approve")
    response = c.get(PATH)
    data = response.json()
    assert data["analysis_revision"] == ident and not data["public"]
    assert "name" not in data["records"][0] and "Senate" not in response.text
    assert data["evidence"] == [{"turn": 2, "start_ms": 12000, "end_ms": 13000}]
    headers = {"If-None-Match": response.headers["ETag"]}
    assert c.get(PATH, headers=headers).status_code == 304
    assert c.get(PATH, headers=headers | {"Authorization": "wrong"}).status_code == 401
    params = {"revision": data["revision"], "analysis_revision": ident}
    assert c.get(PATH, params=params).status_code == 200
    an.decide(db, s, ident, "test", "withdraw")
    assert c.get(PATH).status_code == 404 and c.get(PATH, params=params).status_code == 409
    an.decide(db, s, ident, "test", "approve")
    new_run, _ = reviewed_example(db, s)
    assert c.get(PATH, headers=headers).json() == {"error": "analysis_changed"}
    with pytest.raises(ValueError):
        an.decide(db, s, ident, "test", "approve")
    new_plan = an.prepare(db, s, new_run, "17-2")
    assert [r[0] for r in new_plan["rows"]] == [2, 3]
    assert new_plan["verified"]["1"]["id"] == 101
    section = an.stage(db, an.execute(new_plan, "fixture", provider))
    an.decide(db, s, section, "test", "approve")
    q = {
        "revision": data["revision"],
        "context_revision": data["context_revision"],
        "section": "17-2",
    }
    current = c.get(PATH, params=q).json()
    assert current["records"][0]["legislator_id"] == 101
    assert current["bills"] == [{"session_id": 3, "bill_id": 12345}]
    assert c.get(PATH, params=q | {"section": "17-4"}).status_code == 404
    reconcile(db, s, third=42)
    assert c.get(PATH, params=q).json() == {"error": "context_changed"}
    with db:
        db.execute("UPDATE meetings SET status='cancelled'")
    assert c.get(PATH).status_code == 404


def test_evaluate_only_labeled_anchors(env):
    db, settings, run, _ = env
    ident = an.stage(db, an.execute(an.prepare(db, settings, run), "fixture", provider))
    labels = [{"turn": 2, "name": "Senate"}, {"turn": 1, "name": "Other"}]
    ref = {"version": 1, "run": run, "labels": labels}
    scores = an.evaluate(db, ident, json.dumps(ref))
    assert scores["labeled"] == 2 and scores["labeled_anchors"] == 1
    assert scores["extracted_names"] == {"compared": 1, "correct": 1}
    assert scores["affiliation_accuracy"] is scores["position_accuracy"] is None
    labels.append(labels[0])
    with pytest.raises(ValueError, match="invalid labels"):
        an.evaluate(db, ident, json.dumps(ref))
