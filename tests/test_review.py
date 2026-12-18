from types import SimpleNamespace

import pytest

from meeting_media.events import derive
from meeting_media.review import Omission, Sample, Selection, evaluate, suggest

ASSET = "3c29ac5e-2a84-4ee9-bfca-e3aac7df1836"


def cue(i, start, text):
    return SimpleNamespace(cue_id=str(i), start_ms=start, end_ms=start + 1000, text=text)


def test_review_preserves_timeline_and_ignores_music():
    cues = [cue(0, 0, "Opening"), cue(1, 6000, "Whoa, whoa"), cue(2, 400000, "Back")]
    t = SimpleNamespace(
        cues=cues, recording_key="mtleg:asset:" + ASSET, revision="v1", duration_ms=410000
    )
    rows = [
        Sample(
            asset=ASSET,
            revision="v1",
            cue_id=c.cue_id,
            caption_ms=c.start_ms,
            observed_ms=at,
            error_ms=None if at is None else c.start_ms - at,
            notes="",
        )
        for c, at in zip(cues, [None, 1000, 396000], strict=True)
    ]
    selection = Selection(
        asset=ASSET,
        revision="v1",
        samples={"0": "clipped", "1": "music", "2": "speech"},
        omit=[Omission(first="1", resume="2", reason="recess", evidence="announcement")],
    )
    report, kept = evaluate(t, rows, selection)
    assert kept == [cues[0], cues[2]] and len(t.cues) == 3
    assert report["speech_errors_ms"] == [4000]
    assert report["omissions"][0]["cue_ids"] == ["1"]
    with pytest.raises(ValueError, match="exclusion covers"):
        evaluate(
            t,
            rows,
            selection.model_copy(
                update={"omit": [selection.omit[0].model_copy(update={"resume": None})]}
            ),
        )
    with pytest.raises(ValueError, match="different revision"):
        evaluate(t, rows, selection.model_copy(update={"revision": "old"}))
    rows[1].error_ms = 11
    with pytest.raises(ValueError, match="inconsistent"):
        evaluate(t, rows, selection)


def test_silence_without_break_is_not_a_recess():
    speech = " ".join(str(i) for i in range(40))
    cues = [cue(0, 0, speech), cue(1, 55000, "Yeah"), cue(2, 400000, speech)]
    assert not suggest(cues)
    cues[0].text += " We will take a break."
    assert suggest(cues)[0]["reason"] == "recess"


def test_occurrences_and_anchor_candidates():
    meeting = {"key": "mtleg:standing:session-2:1512", "session_id": 2, "code": "CWH"}
    link = {"id": 1519, "nomadAssetUuid": ASSET, "actualStartDate": "2025-02-18T13:00:00"}
    markers = [
        {
            "id": i,
            "text": label,
            "timeStamp": f"2025-02-18T13:0{i}:00",
            "nomadAssetUuid": ASSET,
            "billCuePoints": [{"billId": 7}] if i in (2, 3) else [],
        }
        for i, label in enumerate(
            ["7. Second Reading of Bills", "HB 123", "HB 123", "8. Third Reading of Bills"], 1
        )
    ]
    events, spans = derive(meeting, link, markers[::-1], "v1", 230000)
    assert len(events) == len(spans) == 4
    assert spans[1]["bill_refs"] == spans[2]["bill_refs"] == [{"session_id": 2, "bill_id": 7}]
    assert spans[1]["kind"] == "second_reading"
    assert spans[1]["proceeding_key"] != spans[2]["proceeding_key"]
    assert not spans[-1]["bill_refs"]
    assert all(s["end_ms"] is None and s["start_ms"] is None for s in spans)
    assert [v["offset_ms"] for v in events[1]["candidate_offsets"]] == [60000, 120000]
    assert "out_of_bounds" in events[-1]["candidate_offsets"][1]["evidence"]
    assert derive(meeting, link, [], "v1", 230000) == ([], [])
    with pytest.raises(ValueError, match="asset mismatch"):
        derive(meeting, link, [markers[0] | {"nomadAssetUuid": "TBD"}], "v1", 230000)
