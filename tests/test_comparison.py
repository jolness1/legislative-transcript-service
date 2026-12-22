import itertools
import json
from zipfile import ZipFile

import httpx
import pytest

from meeting_media import comparison
from meeting_media.asr import Input, plan
from meeting_media.metrics import assignment, edits, speaker_metrics, tokens
from meeting_media.report import reference, report, score
from meeting_media.store import digest
from meeting_media.targets import TARGETS
from meeting_media.trials import connect_trials, reserve, save


def test_edit_trace():
    r = edits(tokens("I can't vote for HB 3."), tokens("i CANT vote HB 4"))
    assert (r["N"], r["D"], r["S"], r["I"]) == (6, 1, 1, 0)
    assert r["errors"][0][3] == "for"
    assert r["wer"] == 2 / 6
    assert edits([], ["noise"])["wer"] is None
    assert edits(["x"], [])["deletion_rate"] == 1


def test_diarization():
    assert set(assignment([[2, 1], [1, 3]])) == {(0, 1), (1, 0)}
    turns = [
        {"start_ms": i * 1000, "end_ms": (i + 1) * 1000, "text": str(i), "speaker": s}
        for i, s in enumerate("ABA")
    ]

    def metrics(labels, full=True):
        units = [t | {"cluster": l} for t, l in zip(turns, labels, strict=True)]
        return speaker_metrics([(turns, units, full)])

    r = metrics("212")
    assert r["der"] == r["cpwer"] == 0
    assert r["short_correct"] == r["nonadjacent_consistency"] == 1
    assert metrics("111")["merge_rate"] == 2 / 3
    assert metrics("111")["der"] == 1 / 3
    assert metrics("123")["split_or_missing_rate"] == 1
    assert metrics(["1", None, "1"])["unassigned"] == 1
    assert "der" not in metrics("212", False)
    assert "der" not in metrics([None] * 3)


def test_held_out_selection(tmp_path):
    a = Input("asset", "src", tmp_path, "hash", 125000, 11998000, 1)
    rows = comparison.windows("judiciary", a, "hearing", 42)
    assert rows == comparison.windows("judiciary", a, "hearing", 42)
    assert rows != comparison.windows("judiciary", a, "hearing", 3)
    assert len(rows) == 12 and rows[0][0] == 125000 and rows[-1][1] == 12123000
    assert all(x[1] <= y[0] for x, y in itertools.pairwise(rows))


def test_review_pipeline(tmp_path, monkeypatch):
    path = tmp_path / "sample.flac"
    path.write_bytes(b"fixture")
    asset = TARGETS["judiciary"].asset
    a = Input(asset, "src", path, digest(path.read_bytes()), 125000, 90000, 1)
    monkeypatch.setattr(comparison, "source", lambda name: ({"segments": []}, path))
    monkeypatch.setattr(comparison, "baseline", lambda target: [])
    info = plan(a, "assemblyai")
    db = connect_trials(tmp_path)
    reserve(db, info)
    raw = {
        "status": "completed",
        "words": [
            {"start": 0, "end": 100, "speaker": "Z", "text": "private</script>"},
            {"start": 900, "end": 950, "speaker": "Z", "text": "excluded"},
        ],
    }
    save(db, tmp_path / "runs" / info["job"], info, httpx.Response(200, json=raw))
    db.close()
    data = comparison.dataset(tmp_path, [a], "short", ["assemblyai", "deepgram"], 42)
    dest = report(tmp_path, data)
    assert json.loads((dest / "report.json").read_bytes())["aggregate"] == []
    assert "private</script>" not in (dest.parent / "review.html").read_text()
    m = json.loads((dest.parent / "mapping.json").read_bytes())[0]
    assert m["providers"] == {"A": "assemblyai", "CC": "CC"}
    prefix = m["id"] + ":"
    annotations = {
        "bindings": [m["binding"]],
        "values": {
            prefix + k: v
            for k, v in {
                "state": "Speech",
                "turns": "125000 | 125100 | A | private script missing\n125900|126000|?|[inaudible]",
                "A:missed": "1",
                "A:bill": "wrong",
                "note": "secret",
                "identity": "confidential",
                "verified": "1",
            }.items()
        },
    }
    out = report(tmp_path, data, annotations)
    results = json.loads((out / "report.json").read_bytes())
    by_provider = {r["provider"]: r for r in results["aggregate"]}
    assert by_provider["assemblyai"]["D"] == 1 and by_provider["CC"]["D"] == 3
    assert by_provider["assemblyai"]["critical"]["bill"] == {"wrong": 1}
    assert by_provider["assemblyai"]["named_recall"] == 0
    with ZipFile(out / "diagnostics.zip") as z:
        content = z.read("summary.json")
        assert all(t not in content for t in (b"private", b"secret", b"confidential", b"excluded"))
    annotations["bindings"] = []
    with pytest.raises(ValueError, match="revision"):
        report(tmp_path, data, annotations)


def test_annotation_bounds_and_silence():
    case = {
        "id": "x",
        "category": "challenge",
        "name": "house",
        "start_ms": 0,
        "end_ms": 100,
        "candidates": {"CC": [{"text": "fabricated", "start_ms": 0, "end_ms": 50}]},
    }
    mapping = [{"binding": "y", "providers": {"CC": "CC"}}]
    with pytest.raises(ValueError):
        reference(case, "0|120|?|test")
    with pytest.raises(ValueError):
        reference(case, "0|100|A|yes\n50|70|?|[inaudible]")
    with pytest.raises(ValueError):
        score([case], mapping, {"bindings": ["y"], "values": {"x:state": "Exclude"}})
    r = score([case], mapping, {"bindings": ["y"], "values": {"x:state": "No speech"}})
    assert r["aggregate"][0]["silence_insertions"] == 1


def test_workflow_is_offline_by_default(monkeypatch):
    from typer.testing import CliRunner

    from meeting_media import bench_cli

    events = []

    def record(name):
        def handler(*args, **kwargs):
            events.append(name)

        return handler

    for n in ("plan", "prepare", "alignment", "costs", "run_trials", "compare", "download"):
        monkeypatch.setattr(bench_cli, n, record(n))
    runner = CliRunner()
    result = runner.invoke(bench_cli.benchmark, ["workflow"])
    assert result.exit_code == 0, result.output
    assert events == ["plan", "prepare", "alignment", "costs", "compare"]
    result = runner.invoke(
        bench_cli.benchmark, ["workflow", "--execute", "--confirm-account-limits"]
    )
    assert result.exit_code != 0 and "run_trials" not in events
    result = runner.invoke(
        bench_cli.benchmark, ["workflow", "--execute", "--providers", "assemblyai"]
    )
    assert result.exit_code != 0 and "run_trials" not in events


def test_reviewed_without_verbatim_reference():
    case = {"id": "x", "category": "challenge", "name": "senate", "start_ms": 0, "end_ms": 100}
    mapping = [{"binding": "y", "providers": {"C": "deepgram"}}]
    values = {
        "x:state": "Reviewed",
        "x:C:name": "wrong",
        "x:C:hallucinations": "2",
        "x:turns": "notes only",
    }
    result = score([case], mapping, {"bindings": ["y"], "values": values})
    assert result["aggregate"] == [] and result["speakers"] == []
    assert result["status"] == {"Reviewed": 1}
    flags = result["windows"][0]["feedback"]["deepgram"]
    assert flags["critical"]["name"] == "wrong" and flags["hallucinations"] == 2


@pytest.mark.parametrize(
    "spoken",
    ["two-oh-eight", "two zero eight", "two-hundred and eight", "two hundred eight", "208"],
)
def test_bill_reading_copy(spoken):
    from meeting_media.bill_display import format_bills

    assert format_bills(f"senate bill {spoken}, as amended.") == "Senate Bill 208, as amended."
    assert format_bills("HB one twenty one. SB sixty-three.") == "House Bill 121. Senate Bill 63."
    assert format_bills("SB two thirty six") == "Senate Bill 236"
    for original in [
        "two hundred dollars",
        "House Bill unclear",
        "SB one twenty forty",
        "House District thirty nine",
    ]:
        assert format_bills(original) == original
