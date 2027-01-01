"""Fictional, ephemeral Tracker contract data. No audio processing or API keys."""

import json
from contextlib import closing
from datetime import UTC, date, datetime
from pathlib import Path

import httpx

from . import assignments, events, montana, references, trials
from . import canonical as pipeline
from .config import Settings
from .store import connect, digest

ASSET = "00000000-1111-4444-8888-000000000001"
ITEM = "00000000-1111-4444-8888-000000000002"
KEY = "mtleg:standing:session-3:101"
DAY = "2027-01-05"
AT = DAY + "T16:00:00+00:00"
BASE = "/v1/recordings/" + ASSET
PATH = BASE + "/transcript"
LINK = {
    "id": 17,
    "standingCommitteeMeetingId": 101,
    "nomadAssetUuid": ASSET,
    "actualStartDate": DAY + "T09:00:00",
}


def schedule(db, s):
    row = {
        "id": 101,
        "meetingTime": DAY + "T09:00:00",
        "status": "scheduled",
        "standingCommittee": {
            "sessionId": 3,
            "committeeDetails": {"committeeCode": {"code": "JUH", "name": "Demo Judiciary"}},
        },
    }
    with db:
        montana.schedule(db, s, "standing", row, 3, AT, date.fromisoformat(DAY))
        montana.link(db, LINK, AT)
        montana.observe_item(
            db,
            {
                "title": "Judiciary",
                "itemId": ITEM,
                "video": {"assetId": ASSET, "fullHlsUrl": "archive"},
            },
            AT,
        )


def manifest(s, data=b"synthetic audio"):
    folder = s.root / "audio" / ASSET
    folder.mkdir(parents=True, exist_ok=True)
    file = digest(data) + ".m4a"
    (folder / file).write_bytes(data)
    return {
        "asset": ASSET,
        "item": ITEM,
        "file": file,
        "config": {"channels": 1},
        "duration_ms": 90000,
        "audio_hash": digest(data),
        "coverage": "complete",
        "timeline": "estimated",
        "segments": [{"sequence": 1, "start_ms": 0, "end_ms": 90000, "epoch": 0}],
    }


def result():
    return {
        "transcription_id": "private-provider-id",
        "audio_duration_secs": 90,
        "words": [
            {"text": "Opening.", "type": "word", "start": 0, "end": 1, "speaker_id": "speaker_7"},
            {"text": "Senate", "type": "word", "start": 12, "end": 12.5, "speaker_id": "speaker_5"},
            {"type": "spacing", "text": " "},
            {
                "text": "Bill two oh eight.",
                "type": "word",
                "start": 12.5,
                "end": 13,
                "speaker_id": "speaker_5",
            },
            {"text": "No.", "type": "word", "start": 13, "end": 14, "speaker_id": "speaker_7"},
            {"text": "[applause]", "type": "audio_event", "start": 14, "end": 15},
            {"text": "Unknown.", "type": "word", "start": 60, "end": 61},
        ],
    }


def reconcile(db, s, third=45, opening=True):
    points = [
        (1, 0, "Call to order" if opening else "Other", None),
        (2, 10, "SB 208", 12345),
        (3, third, "Recess", None),
        (4, 55, "SB 208", 12345),
    ]
    markers = [
        {
            "id": i,
            "timeStamp": DAY + f"T09:00:{sec:02}",
            "nomadAssetUuid": ASSET,
            "text": text,
            "billCuePoints": [{"billId": bill}] if bill else [],
        }
        for i, sec, text, bill in points
    ]
    events.reconcile(db, s.root, [LINK | {"markers": markers}], [])


class DemoSettings(Settings):
    directory: Path

    @property
    def root(self):
        return self.directory


def reviewed_example(db, s):
    """Fictional editorial decision at a fixed fixture clock."""
    clock = datetime(2027, 1, 12, 16, tzinfo=UTC)
    references.sync(db, s, 3, Path(__file__).parent, now=clock)
    run = assignments.propose(db, assignments.archive(db, s, ASSET), clock=clock)
    batch = {
        "version": 1,
        "reviewer": "demo",
        "seconds": 1,
        "run": run,
        "previous": 0,
        "edits": [
            {
                "turns": [2],
                "identity": "legislator:3:101",
                "action": "correct",
                "reason": "fictional example",
            }
        ],
    }
    version = assignments.submit(db, json.dumps(batch))
    return run, assignments.activate(db, run, version)


def example(directory: Path, *, reviewed=False):
    directory.mkdir(exist_ok=False)
    s = DemoSettings(
        environment="fixtures",
        session_id=3,
        pre_session_start=date(2026, 12, 14),
        nonstanding_codes=(),
        directory=directory,
    )
    with closing(connect(s.root)) as db:
        schedule(db, s)
        pipeline.register(db, s, ASSET, manifest(s))
        source, _ = pipeline.prepared(db, s, ASSET)
        request = pipeline.plan(source, s.primary_asr)
        root = s.root / "asr"
        with closing(trials.connect_trials(root)) as ledger:
            trials.reserve(ledger, request)
            trials.save(
                ledger, root / "runs" / request["job"], request, httpx.Response(200, json=result())
            )
            trials.change(ledger, request["job"], "complete", completed=1799164800)
        pipeline.promote(db, s, ASSET)
        reconcile(db, s)
        if reviewed:
            run, _ = reviewed_example(db, s)
            example_analysis(db, s, run)
    return s


def example_analysis(db, s, run):
    from . import analysis
    from .summaries import Reply

    def fixture(req):
        payload = (
            {
                "records": [
                    {
                        "anchor": 2,
                        "observations": [
                            {
                                "kind": "uncertainty",
                                "text": "A bill number was spoken without an explicit position.",
                                "turns": [2],
                            }
                        ],
                    }
                ]
            }
            if req["stage"] == "extract"
            else {
                "points": [
                    {"kind": "overview", "text": "Senate Bill 208 was mentioned.", "turns": [2]}
                ]
            }
        )
        return Reply(model="demo", output=json.dumps(payload))

    plan = analysis.prepare(db, s, run)
    identifier = analysis.stage(db, analysis.execute(plan, "demo", fixture))
    analysis.decide(db, s, identifier, "demo", "approve")
