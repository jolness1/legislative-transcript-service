import json
from dataclasses import replace
from decimal import Decimal

import httpx
import pytest

from meeting_media.asr import PROVIDERS, Input, normalize, plan
from meeting_media.store import digest
from meeting_media.trials import execute, total


@pytest.fixture
def audio(tmp_path, monkeypatch):
    for n in PROVIDERS:
        monkeypatch.setenv(n.upper() + "_API_KEY", "mock")
    p = tmp_path / "fixture.m4a"
    p.write_bytes(b"sample bytes")
    return Input("asset", "full", p, digest(p.read_bytes()), 125000, 90000, 1)


def submit(audio, providers, handler, **kwargs):
    flags = {"budget": Decimal(2), "confirmed": True, "execute": True, "poll_seconds": 2} | kwargs
    return execute(
        audio.path.parent, [audio], providers, transport=httpx.MockTransport(handler), **flags
    )


def test_same_audio_and_no_duplicate(audio):
    calls = []

    def handler(r):
        calls.append(r.url.path)
        if r.url.path.endswith("upload"):
            assert r.content == audio.path.read_bytes()
            return httpx.Response(200, json={"upload_url": "https://example.org/audio"})
        if r.url.path.endswith("transcript"):
            body = json.loads(r.content)
            assert (
                body["speech_models"] == ["assemblyai-stt-3-7"]
                and body["disfluencies"]
                and body["speaker_labels"]
            )
            return httpx.Response(200, json={"id": "abc"})
        if r.method == "GET":
            return httpx.Response(
                200,
                json={
                    "status": "completed",
                    "words": [{"text": "um", "start": 100, "end": 500, "speaker": "A"}],
                },
            )
        if r.url.host == "api.elevenlabs.io":
            assert (
                b"scribe_v3" in r.content
                and b"no_verbatim" in r.content
                and audio.path.read_bytes() in r.content
            )
            return httpx.Response(
                200,
                json={
                    "words": [
                        {
                            "type": "word",
                            "start": 0.1,
                            "end": 0.5,
                            "text": "um",
                            "speaker_id": "speaker_0",
                        },
                        {"type": "audio_event", "start": 1, "end": 2, "text": "music"},
                    ]
                },
            )
        assert (
            r.url.params["diarize_model"] == "v2"
            and r.url.params["model"] == "nova-3"
            and r.content == audio.path.read_bytes()
        )
        return httpx.Response(
            200,
            json={
                "results": {
                    "channels": [
                        {
                            "alternatives": [
                                {
                                    "words": [
                                        {
                                            "word": "um",
                                            "start": 0.1,
                                            "end": 0.5,
                                            "speaker": 0,
                                            "speaker_confidence": 0.8,
                                        }
                                    ]
                                }
                            ]
                        }
                    ]
                }
            },
        )

    rows = submit(audio, list(PROVIDERS), handler)
    assert [r["state"] for r in rows] == ["complete"] * 3
    assert submit(audio, list(PROVIDERS), handler) == rows
    assert len(calls) == 5
    labels = set()
    for row in rows:
        folder = audio.path.parent / "runs" / row["job"]
        assert digest((folder / (row["raw_hash"] + ".json")).read_bytes()) == row["raw_hash"]
        result = json.loads((folder / "normalized.json").read_bytes())
        assert result["units"][0]["start_ms"] == 125100
        labels.add(result["units"][0]["cluster"])
        assert result["request"]["audio_hash"] == audio.audio_hash
        assert "00:02:05.100" in (folder / "review.vtt").read_text()
    assert len(labels) == 3


@pytest.mark.parametrize(
    "flags",
    [
        {"confirmed": False},
        {"execute": False},
        {"budget": Decimal("NaN")},
        {"budget": Decimal("0.01")},
    ],
)
def test_guard(audio, flags):
    with pytest.raises(ValueError):
        submit(audio, list(PROVIDERS), lambda r: pytest.fail(), **flags)


def test_no_key_or_invalid_input(audio, monkeypatch):
    monkeypatch.delenv("ELEVENLABS_API_KEY")
    with pytest.raises(ValueError, match="credentials"):
        submit(audio, list(PROVIDERS), lambda r: pytest.fail())
    with pytest.raises(ValueError):
        plan(replace(audio, duration_ms=40000000), "assemblyai")
    assert total([plan(audio, n) for n in PROVIDERS]) >= Decimal("0.021")


@pytest.mark.parametrize(
    ("error", "state"), [(429, "failed"), (500, "uncertain"), (0, "uncertain"), (200, "partial")]
)
def test_no_resubmission(audio, error, state):
    def handler(request):
        if not error:
            raise httpx.ReadTimeout("ambiguous")
        return httpx.Response(error, json={"words": []})

    assert submit(audio, ["elevenlabs"], handler)[0]["state"] == state
    assert submit(audio, ["elevenlabs"], lambda r: pytest.fail())[0]["state"] == state


def test_poll_restart(audio):
    def handler(request):
        if request.method == "GET":
            return httpx.Response(503)
        return httpx.Response(200, json={"upload_url": "mock", "id": "xyz"})

    assert submit(audio, ["assemblyai"], handler)[0]["state"] == "pending"

    def resume(request):
        assert request.method == "GET" and request.url.path.endswith("xyz")
        return httpx.Response(
            200,
            json={
                "status": "completed",
                "utterances": [{"text": "Hello", "start": 0, "end": 1000}],
            },
        )

    assert submit(audio, ["assemblyai"], resume)[0]["state"] == "complete"


def test_invalid_timing(audio):
    info = plan(audio, "elevenlabs")
    with pytest.raises(ValueError):
        normalize(info, json.dumps({"words": [{"start": 0.3, "end": 0.2, "text": "test"}]}))


def test_deepgram_terminal_rounding(audio):
    info = plan(audio, "deepgram")

    def result(end, extra=False, duration=90):
        words = [{"word": "has", "start": 89.795, "end": end}]
        return json.dumps(
            {
                "metadata": {"duration": duration},
                "results": {
                    "channels": [{"alternatives": [{"words": words * (2 if extra else 1)}]}]
                },
            }
        )

    unit = normalize(info, result(90.034996))["units"][0]
    assert unit["reported_end_ms"] == 215035 and unit["end_ms"] == 215000
    with pytest.raises(ValueError):
        normalize(info, result(92.101))
    assert normalize(info, result(90.855))["units"][0]["reported_end_ms"] == 215855
    with pytest.raises(ValueError):
        normalize(info, result(90.855, duration=91))
    with pytest.raises(ValueError):
        normalize(info, result(90.035, True))


def test_recover_saved_response_without_post(audio, monkeypatch):
    from meeting_media import trials

    info = plan(audio, "assemblyai")
    db = trials.connect_trials(audio.path.parent)
    folder = audio.path.parent / "runs" / info["job"]
    trials.reserve(db, info)
    response = httpx.Response(
        200, json={"status": "completed", "words": [{"start": 0, "end": 100, "text": "test"}]}
    )

    def reject(*args):
        raise ValueError("old parser")

    with monkeypatch.context() as patch:
        patch.setattr(trials, "normalize", reject)
        trials.save(db, folder, info, response)
    row = trials.lookup(db, info["job"])
    assert row["state"] == "partial"
    evidence = folder / (row["raw_hash"] + ".json")
    evidence.write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum"):
        trials.normalize_saved(db, folder, info)
    evidence.write_bytes(response.content)
    trials.normalize_saved(db, folder, info)
    result = trials.lookup(db, info["job"])
    assert result["state"] == "complete" and result["completed"] == row["completed"]
    with pytest.raises(ValueError, match="partial"):
        trials.normalize_saved(db, folder, info)
    db.close()


def test_deepgram_repeated_word_overlap(audio):
    info = plan(audio, "deepgram")

    def response(start, word="i", speaker=1):
        words = [
            {"word": "i", "start": 1, "end": 1.64, "speaker": 1},
            {"word": word, "start": start, "end": 1.1, "speaker": speaker},
        ]
        return json.dumps(
            {
                "metadata": {"duration": 90},
                "results": {"channels": [{"alternatives": [{"words": words}]}]},
            }
        )

    units = normalize(info, response(0.925))["units"]
    assert len(units) == 2 and units[1]["reported_start_ms"] == 125925
    assert units[0]["start_ms"] == units[1]["start_ms"] == 126000
    for raw in [response(0.8), response(0.925, "me"), response(0.925, speaker=2)]:
        with pytest.raises(ValueError):
            normalize(info, raw)
