import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from meeting_media import assessment
from meeting_media import assignments as a
from meeting_media import attribution as rules
from meeting_media import references as ref
from meeting_media.demo import ASSET, example
from meeting_media.store import connect

FIXTURE = Path("src/meeting_media")
NOW = datetime(2027, 1, 12, 16, tzinfo=UTC)
ALEX = "legislator:3:101"
INTRO = "My name is Alex Example. I represent House District thirty-nine."


@pytest.fixture
def env(tmp_path):
    s = example(tmp_path / "demo")
    db = connect(s.root)
    key = ref.sync(db, s, 3, FIXTURE, now=NOW)
    source = a.archive(db, s, ASSET)
    yield db, s, source, ref.snapshot(db, key)
    db.close()


def sample(src, *texts):
    return src | {
        "meeting": src["meeting"] | {"day": "2027-01-12", "code": "H-TEST"},
        "sections": [src["sections"][1] | {"bills": [{"session_id": 3, "bill_id": 901}]}],
        "turns": [
            {
                "id": i,
                "speaker": k,
                "text": t,
                "start_ms": 20000 + 1500 * i,
                "end_ms": 21000 + 1500 * i,
                "first_word": 10 * i,
                "word_count": 10,
            }
            for i, (k, t) in enumerate(texts, 1)
        ],
    }


def test_upgrade_v3(tmp_path):
    db = sqlite3.connect(tmp_path / "media.sqlite")
    for i in (1, 2, 3):
        db.executescript(Path(f"src/meeting_media/{i:03}.sql").read_text())
    db.execute("INSERT INTO archive_audio VALUES('asset','key','manifest')")
    db.commit()
    db.close()
    db = connect(tmp_path)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 4
    assert db.execute("SELECT manifest FROM archive_audio").fetchone()[0] == "manifest"
    db.close()


def test_http(env, monkeypatch):
    db, s, _, pair = env
    s = s.model_copy(
        update={"environment": "development", "reference_base": "https://tracker.test"}
    )
    monkeypatch.setenv("TRACKER_REFERENCE_TOKEN", "export")
    monkeypatch.setenv("TRANSCRIPT_API_TOKEN", "reader")
    seen = []

    def respond(req):
        assert req.headers["authorization"] == "Bearer export"
        seen.append(req.url.path)
        if "if-none-match" in req.headers:
            return httpx.Response(304)
        return httpx.Response(
            200, content=(FIXTURE / req.url.path[1:]).read_bytes(), headers={"etag": '"ok"'}
        )

    for delta in (0, 5, 22, 1500):
        assert (
            ref.sync(
                db,
                s,
                3,
                due=True,
                now=NOW + timedelta(minutes=delta),
                transport=httpx.MockTransport(respond),
            )
            == pair["id"]
        )
    assert len(seen) == 3 and all(p.endswith("/latest.json") for p in seen)
    assert ref.health(db, 20, NOW + timedelta(days=2))[0]["roster"]["stale"]
    with pytest.raises(ValueError):
        ref.sync(
            db,
            s,
            3,
            transport=httpx.MockTransport(
                lambda r: httpx.Response(200, content=b'{"schema_version":1,"schema_version":2}')
            ),
        )
    row = ref.health(db, 20, NOW)[0]
    assert row["current"] == pair["id"] and row["error"]


@pytest.mark.parametrize(
    "bad", ["session", "unsafe", "duplicate", "range", "dangling", "hash", "version"]
)
def test_invalid(env, bad):
    _, _, _, p = env
    m, r, b = p["manifest"], p["roster"], p["bills"]
    if bad == "session":
        m["session_id"] = 2
    if bad == "unsafe":
        r["staff"][0]["id"] = 2**53
    if bad == "duplicate":
        r["legislators"] *= 2
    if bad == "range":
        r["legislators"][0]["terms"][0]["end"] = "2026-01-01"
    if bad == "dangling":
        b["bills"][0]["sponsor_id"] = 123
    if bad == "hash":
        m["roster"]["sha256"] = "bad"
    if bad == "version":
        b["schema_version"] = 2
    with pytest.raises(ValueError):
        ref.check_manifest(m, 3)
        ref.validate(m, r, b)


def test_context(env):
    _, _, src, p = env
    src = sample(src, (1, INTRO))
    out = rules.infer(src, p)
    assert out["people"][ALEX]["member"] and out["people"]["staff:3:101"]["kind"] == "staff"
    v = out["groups"][0]["variants"]
    assert v["names"]["status"] == "unknown" and v["district"]["identity"] == ALEX
    assert v["recognition"]["alternatives"][0]["features"]["bill"]
    p["roster"]["committees"].append(p["roster"]["committees"][0] | {"id": 42})
    changed = rules.infer(src, p, prior=out)
    assert changed["hints"]["committee"] == "ambiguous" and not changed["people"][ALEX]["member"]
    assert rules.infer(src, p, prior=changed)["groups"][0] is changed["groups"][0]
    src["meeting"]["code"] = "CWS"
    assert rules.infer(src, p)["hints"]["committee"] == "floor"
    src["meeting"].update(session_id=None, kind="nonstanding", legislature_id=3)
    assert ALEX not in rules.infer(src, p)["people"]


def test_replacement_and_namesake(env):
    _, _, src, p = env
    src = sample(src, (1, INTRO))
    rows = p["roster"]["legislators"]
    rows.append(rows[0] | {"id": 102, "terms": [rows[0]["terms"][0] | {"start": "2027-01-12"}]})
    assert rules.infer(src, p)["groups"][0]["variants"]["recognition"]["status"] == "ambiguous"
    rows[0]["terms"][0]["end"] = "2027-01-12"
    assert (
        rules.infer(src, p)["groups"][0]["variants"]["recognition"]["identity"]
        == "legislator:3:102"
    )
    rows[1]["name"] = "Keri Seekins-Crow"
    v = rules.infer(sample(env[2], (1, "I'm Carrie Sieckenskrow.")), p)["groups"][0]["variants"][
        "recognition"
    ]
    assert v["identity"] is None and v["alternatives"][0]["identity"] == "legislator:3:102"


@pytest.mark.parametrize(
    "interruption", ["", "Recess", "Roll call", "Acting chair", "Sorry", "A question"]
)
def test_recognition(env, interruption):
    _, _, src, p = env
    rows = [(1, "Representative Example.")]
    if interruption:
        rows.append((3, interruption))
    rows.append((2, "Thank you, Mr. Chair. My name is Alex Example."))
    out = rules.infer(sample(src, *rows), p)
    assert out["groups"][0]["variants"]["recognition"]["identity"] is None
    assert out["groups"][1]["variants"]["recognition"]["identity"] == (
        None if interruption else ALEX
    )


def test_conflicts(env):
    _, _, src, p = env
    src = sample(
        src,
        (1, INTRO + " House Bill thirteen."),
        (2, "My name is Bea Test. T-E-S-T."),
        (3, "My name is Joe Doe."),
        (3, "I am Ann Kay."),
    )
    out = rules.infer(src, p)
    assert out["groups"][0]["variants"]["recognition"]["status"] == "ambiguous"
    assert out["groups"][1]["variants"]["recognition"]["identity"].startswith("witness:")
    assert out["groups"][2]["conflict"]
    src["sections"][0]["start_ms"] = 20000
    assert rules.infer(src, p)["groups"][0]["variants"]["recognition"]["identity"] == ALEX
    assert rules.testimony("I do not support the bill.")["stance"] == "unknown"
    assert rules.testimony("I represent myself. I support the amendment if revised.") == {
        "capacity": "personal",
        "organization": None,
        "scope": "amendment",
        "stance": "conditional",
    }
    assert (
        rules.testimony("I represent Test Association in support.")["organization"]
        == "Test Association"
    )


def batch(run, previous, *edits):
    return json.dumps(
        {
            "version": 1,
            "run": run,
            "reviewer": "test",
            "previous": previous,
            "seconds": 30,
            "edits": [dict(reason="heard", **e) for e in edits],
        }
    )


def test_review(env):
    db, _, src, _p = env
    src = sample(src, (1, INTRO), (2, "Hello."), (1, "Again."), (3, "A visitor."))
    run = a.propose(db, src, clock=NOW)
    assert a.propose(db, src, clock=NOW) == run
    source, out = a.frozen(db, run)
    edit = {"turns": [1], "action": "confirm", "identity": ALEX}
    event = next(e["id"] for e in out["events"] if e["type"] == "testimony")
    assert (
        a.submit(
            db,
            batch(
                run,
                0,
                edit,
                {
                    "turns": [1],
                    "action": "correct",
                    "event": event,
                    "field": "stance",
                    "value": "unknown",
                },
            ),
        )
        == 1
    )
    for invalid in [
        batch(run, 0, edit),
        batch(run, 1, edit, edit),
        batch(run, 1, edit, edit | {"turns": [5]}),
        batch(run, 1, edit | {"identity": "staff:3:101"}),
    ]:
        with pytest.raises(ValueError):
            a.submit(db, invalid)
    assert len(a.history(db, run)) == 1
    first = a.activate(db, run, 1)
    a.submit(
        db,
        batch(
            run,
            1,
            {"action": "link", "turns": [2, 4], "local_name": "Visitor"},
            {"action": "mixed", "turns": [3], "words": [30, 33]},
        ),
    )
    with pytest.raises(ValueError):
        a.submit(db, batch(run, 2, edit | {"turns": [3]}))
    m = a.mapping(source, out, a.history(db, run))
    assert [r["speaker"] for r in m] == [4, 2, 1, 2]
    labels = json.dumps(
        {
            "version": 1,
            "run": run,
            "labels": [
                {"turn": 1, "identity": ALEX, "kind": "legislator"},
                {"turn": 2, "name": "Other"},
                {"turn": 4, "person": "P1"},
            ],
        }
    )
    report = assessment.report(db, run, labels)
    assert report["unreviewed"] == 1 and report["variants"]["names"]["precision"] is None
    assert (
        report["reviewed_mapping"]["precision"] == 0.5
        and report["reviewed_mapping"]["false_seconds"] == 1
    )
    a.submit(db, batch(run, 2, {"action": "undo", "turns": [1]}))
    assert not a.mapping(source, out, a.history(db, run))[0]["identity"]
    assert a.activate(db, run, 1) == first
    a.revoke(db, first, "withdraw")
    with pytest.raises(ValueError):
        a.activate(db, run, 1)


def test_chamber_quotation_mixed_and_rejection(env):
    db, _, src, p = env
    data = sample(
        src,
        (1, "Senator Example."),
        (2, "Thank you, Mr. Chair. My name is Alex Example."),
        (3, "I am Ann Kay. I'm Bob Smith."),
        (4, 'She said "I support the bill."'),
    )
    out = rules.infer(data, p)
    assert out["mixed"] == [3]
    assert out["groups"][1]["variants"]["recognition"]["status"] == "ambiguous"
    assert not any(e["type"] == "testimony" and e["turn"] == 4 for e in out["events"])
    run = a.propose(db, data, clock=NOW)
    edit = {"action": "correct", "identity": ALEX, "turns": [3]}
    with pytest.raises(ValueError, match="mixed turn"):
        a.submit(db, batch(run, 0, edit))
    reject = batch(run, 0, edit | {"action": "reject", "turns": [2]})
    with pytest.raises(ValueError, match="duplicate"):
        a.submit(db, reject.replace('"version": 1', '"version": 1, "version": 1'))
    a.submit(db, reject)
    assert a.mapping(data, out, a.history(db, run))[1]["identity"] is None


def test_observed_private_review(env):
    _db, _, src, p = env
    src = sample(src, (1, INTRO))
    src["meeting"]["day"] = "2027-01-05"
    p["roster"]["legislators"][0]["terms"][0].update(start=None, basis="observed")
    out = rules.infer(src, p)
    person = out["people"][ALEX]
    assert person["observed"] and person["member"] and not person["eligible"]
    assert out["groups"][0]["variants"]["recognition"]["identity"] == ALEX
    src["meeting"].update(kind="nonstanding", session_id=None, legislature_id=3)
    p["roster"]["committees"][0]["kind"] = "nonstanding"
    p["roster"]["memberships"][0]["kind"] = "nonstanding"
    assert ALEX not in rules.infer(src, p)["people"]


def test_spelling_and_comparison(env):
    db, _, src, _p = env
    src = sample(src, (1, "My name is Alex Exampel."), (2, "I agree."))
    one = a.propose(db, src, clock=NOW)
    _, out = a.frozen(db, one)
    e = next(e for e in out["events"] if e.get("spellings"))
    edit = {
        "action": "correct",
        "turns": [1],
        "identity": ALEX,
        "field": "display_name",
        "event": e["id"],
    }
    with pytest.raises(ValueError):
        a.submit(db, batch(one, 0, edit | {"identity": "staff:3:101"}))
    a.submit(db, batch(one, 0, edit))
    assert assessment.report(db, one)["corrected_turns"] == {1: "My name is Alex Example."}
    assert a.frozen(db, one)[0]["turns"][0]["text"] == "My name is Alex Exampel."
    assert a.mapping(src, out, a.history(db, one))[0]["identity"] is None
    a.submit(db, batch(one, 1, edit | {"action": "undo", "identity": None}))
    assert not assessment.report(db, one)["corrected_turns"]
    two = a.propose(db, src | {"context_revision": "new"}, clock=NOW)
    raw = json.dumps({"version": 1, "run": one, "labels": [{"turn": 1, "person": "A"}]})
    stats = assessment.compare(db, two, one, raw)
    assert stats["current"]["reviewed"] == stats["baseline"]["reviewed"] == 1
    with pytest.raises(ValueError):
        assessment.compare(db, one, a.propose(db, src | {"revision": "other"}, clock=NOW), raw)


def test_sponsor_requires_independent_evidence_and_stays_local(env):
    _, _, src, pair = env
    intro = "My name is Alex Exampel. I represent House District 39."
    text = intro + " Thank you for the opportunity to introduce this bill."
    data = sample(src, (1, text), (1, "My opening remarks."), (2, "Next."), (1, "Another person."))
    groups = rules.infer(data, pair)["groups"]
    assert groups[0]["turns"] == [1, 2] and groups[0]["variants"]["recognition"]["identity"] == ALEX
    assert groups[0]["variants"]["committee"]["identity"] is None
    assert groups[-1]["variants"]["recognition"]["identity"] is None
    for weak in (
        intro,
        text.replace("House District 39", "my neighbors"),
        text.replace("Alex Exampel", "Bob Jones"),
    ):
        assert (
            rules.infer(sample(src, (1, weak)), pair)["groups"][0]["variants"]["recognition"][
                "identity"
            ]
            is None
        )
    stale = {"roster": False, "bills": True}
    assert (
        rules.infer(data, pair, stale)["groups"][0]["variants"]["recognition"]["identity"] is None
    )
    pair["roster"]["legislators"].append(
        pair["roster"]["legislators"][0] | {"id": 102, "name": "Bob Jones"}
    )
    assert rules.infer(data, pair)["groups"][0]["variants"]["recognition"]["status"] == "ambiguous"


@pytest.mark.parametrize(
    "intro",
    [
        "Jamie Stone, S-T-O-N-E. A book says this.",
        "My name is Jamie Stone. That's S-T-O-N-E. I wrote this.",
        "For the record, Jamie Stone, uh, S-T-O-N-E.",
        "My name is Jamie, J-A-M-I-E, Stone, S-T-O-N-E.",
    ],
)
def test_spelled_introductions(env, intro):
    out = rules.infer(sample(env[2], (1, intro)))
    key = out["groups"][0]["variants"]["recognition"]["identity"]
    assert out["people"][key]["name"] == "Jamie Stone"


@pytest.mark.parametrize(
    "interruption,reply,joined",
    [
        ("One minute.", "My next reason.", True),
        ("One minute.", "My name is Pat Jones.", False),
        ("Next opponent.", "Another issue.", False),
        ("Please spell your last name.", "Stone, S-T-O-N-E.", True),
        ("Recess.", "Another issue.", False),
    ],
)
def test_short_procedural_interruption(env, interruption, reply, joined):
    out = rules.infer(sample(env[2], (1, "My name is Jamie Stone."), (2, interruption), (1, reply)))
    assert out["groups"][0]["turns"] == ([1, 3] if joined else [1])
    assert sorted(t for g in out["groups"] for t in g["turns"]) == [1, 2, 3]
    if interruption.startswith("Please"):
        assert out["groups"][0]["variants"]["recognition"]["identity"]


def test_roles_representation_and_review_are_independent(env):
    db, _, src, _ = env
    data = sample(
        src,
        (1, "Good morning. Jamie Stone, S-T-O-N-E. I serve as legal counsel for"),
        (1, "Example Foundation, here to express our strong support for HB 12."),
        (2, "I am Alex Jones here on behalf of Test Council."),
        (1, "I represent myself. I oppose this amendment."),
    )
    run = a.propose(db, data, clock=NOW)
    _, out = a.frozen(db, run)
    role, party, personal = [e for e in out["events"] if e["type"] == "testimony"]
    assert role["end_turn"] == 2 and role["value"]["organization"] == "Example Foundation"
    assert role["value"]["role"] == "legal counsel" and role["value"]["stance"] == "support"
    assert role["value"]["capacity"] == "role"
    assert (
        party["value"]["organization"] == "Test Council"
        and party["value"]["capacity"] == "organization"
    )
    assert personal["value"]["capacity"] == "personal" and personal["value"]["scope"] == "amendment"
    assert personal["value"]["organization"] is None
    a.submit(
        db,
        batch(
            run,
            0,
            {"action": "confirm", "turns": [1], "field": "organization", "event": role["id"]},
        ),
    )
    result = assessment.report(db, run)
    fields = result["testimony"][0]["fields"]
    assert fields["organization"]["reviewed"] == "Example Foundation"
    assert fields["role"]["reviewed"] is None and fields["stance"]["reviewed"] is None
    assert all(not r["identity"] for r in a.mapping(data, out, a.history(db, run)))


@pytest.mark.parametrize(
    "text",
    [
        "This bill is on behalf of the women and children of Montana.",
        "She spoke on behalf of Test Foundation.",
        "I do not represent Test Council.",
        'She said "I represent Test Council."',
        "I represent House District 39.",
    ],
)
def test_no_affiliation_from_indirect_claims(text):
    assert rules.testimony(text)["organization"] is None


def test_role_and_personal_capacity_do_not_make_a_group_endorsement(env):
    data = sample(
        env[2], (1, "I'm director of Example Alliance. I represent myself. I oppose this bill.")
    )
    roles = [e["value"] for e in rules.extract(data) if e["type"] == "testimony"]
    assert [r["capacity"] for r in roles] == ["role", "personal"]
    assert roles[0]["stance"] == "unknown" and roles[1]["stance"] == "opposition"


def test_exchange_boundaries_and_evidence(env):
    src = sample(
        env[2],
        (1, "My name is Jane Stone. S-T-O-N-E."),
        (1, "I'm here on behalf of Test Group."),
        (1, "Thank you."),
    )
    src["turns"][1]["start_ms"] += 5000
    src["turns"][1]["end_ms"] += 5000
    src["turns"][2]["start_ms"] += 5000
    src["turns"][2]["end_ms"] += 5000
    out = rules.infer(src)
    assert out["groups"][0]["turns"] == [1]
    assert out["groups"][1]["variants"]["recognition"]["identity"] is None
    claims = [e for e in out["events"] if e["type"] == "testimony"]
    assert claims[0]["value"]["organization"] is None
    assert claims[1]["value"]["name"] is None
