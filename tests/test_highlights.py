import json
from zipfile import ZipFile

import pytest

from meeting_media import highlights
from meeting_media.ingest import Missing
from meeting_media.report import report


def example(tmp_path):
    return {
        "seed": 42,
        "mode": "hearing",
        "manifest": {
            "judiciary": {
                "segment_count": 1,
                "acquisition": {},
                "segment_hashes": ["xyz"],
                "asset": "a",
                "item": "i",
                "meeting": 97,
            }
        },
        "runs": {},
        "cases": [
            {
                "name": "judiciary",
                "start_ms": 125000,
                "end_ms": 215000,
                "category": "challenge",
                "reason": "opening",
                "audio": {"start_ms": 125000},
                "audio_path": tmp_path / "a.flac",
                "id": "abc",
                "jobs": {"foo": "job"},
                "candidates": {
                    "CC": [],
                    "foo": [
                        {
                            "text": "first",
                            "cluster": "asset:1",
                            "start_ms": 125010,
                            "end_ms": 125100,
                        },
                        {
                            "text": "second",
                            "cluster": "asset:1",
                            "start_ms": 125100,
                            "end_ms": 125230,
                        },
                        {
                            "text": "</script>",
                            "cluster": "asset:2",
                            "start_ms": 125260,
                            "end_ms": 125490,
                        },
                        {
                            "text": "boundary",
                            "cluster": "asset:2",
                            "start_ms": 155000,
                            "end_ms": 155490,
                        },
                    ],
                },
            }
        ],
    }


def test_sample_selection(tmp_path):
    d = example(tmp_path)
    sample = d["cases"][0]
    d["cases"] = [
        sample
        | {
            "id": str(i),
            "start_ms": 125000 + 90000 * i,
            "end_ms": 215000 + 90000 * i,
            "category": "challenge" if i < 7 else "held_out",
        }
        for i in range(12)
    ]
    result = highlights.shortlist(d)
    assert result == highlights.shortlist(d)
    assert len(result["cases"]) == 12
    assert sum(c["category"] == "held_out" for c in result["cases"][:6]) == 2
    assert all(c["end_ms"] - c["start_ms"] == 30000 for c in result["cases"])
    assert len(result["cases"][0]["candidates"]["foo"]) == 3
    assert "CC" not in result["cases"][0]["candidates"]
    d["runs"] = {"job": {"state": "pending"}}
    with pytest.raises(Missing):
        highlights.shortlist(d)


def test_flag_export(tmp_path, monkeypatch):
    d = highlights.shortlist(example(tmp_path))
    monkeypatch.setattr(highlights, "sound", lambda case: "data:audio/wav;base64,AA==")
    page = highlights.page(tmp_path, d)
    assert page.read_text().count("</script>") == 1
    m = json.loads((page.parent / "mapping.json").read_bytes())[0]
    flags = [
        {
            "candidate": "A",
            "kind": "Name",
            "first": 0,
            "last": 1,
            "correction": "private name",
            "text": "spoofed",
        },
        {"candidate": "A", "kind": "Missing", "at": 125420},
    ]
    annotations = {
        "bindings": [m["binding"]],
        "values": {m["id"] + ":flags": flags, m["id"] + ":state": "Reviewed"},
    }
    out = report(tmp_path, d, annotations)
    record = json.loads((out / "report.json").read_bytes())["windows"][0]
    a, b = record["flags"]
    assert a["provider"] == "foo" and a["text"] == "first second" and a["start_ms"] == 125010
    assert a["end_ms"] == 125230 and b["start_ms"] == 125420
    assert "private name" in (out / "report.md").read_text()
    with ZipFile(out / "diagnostics.zip") as z:
        assert b"private name" not in z.read("summary.json")
    for changes in (
        {"first": -1},
        {"last": 5},
        {"kind": "Missing", "at": 222222},
        {"kind": "unknown"},
    ):
        with pytest.raises(ValueError):
            highlights.resolve_flags(d["cases"][0], m, [flags[0] | changes])


def test_local_excerpt_time_origin(tmp_path, monkeypatch):
    import base64
    import wave
    from io import BytesIO

    case = highlights.excerpt(example(tmp_path)["cases"][0], 135000)

    def pcm(args):
        assert args[args.index("-ss") + 1] == "10.0"
        assert args[args.index("-protocol_whitelist") + 1] == "file"
        return bytes(24000 * 2 * 30)

    monkeypatch.setattr(highlights, "command", pcm)
    with wave.open(BytesIO(base64.b64decode(highlights.sound(case).split(",")[1]))) as stream:
        assert stream.getnframes() / stream.getframerate() == 30
    monkeypatch.setattr(highlights, "command", lambda args: b"")
    with pytest.raises(Missing):
        highlights.sound(case)
