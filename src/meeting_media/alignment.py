"""Evaluate reviewed official event clocks and create private navigation sections."""

import itertools
import json
from collections import defaultdict
from statistics import median
from typing import Literal

from pydantic import NonNegativeInt, TypeAdapter

from .ingest import fingerprint, write
from .models import Proceeding
from .montana import uuid
from .review import Strict
from .store import canonical
from .verify import verify

# Local evaluation policy, not a guarantee of precision for future recordings.
EDGE_MS = 10_000


class Observation(Strict):
    asset: str
    revision: str
    meeting: str
    marker_id: int
    label: str
    wall_time: str
    url: str
    first_marker_ms: int
    reported_start_ms: int
    observed_ms: NonNegativeInt | None
    error_ms: int | None
    reported_error_ms: int | None
    confidence: Literal["high", "medium", "low", "uncertain"]
    notes: str


def validate_samples(data, samples, duration):
    events = {e["official_marker_id"]: e for e in data["events"]}
    seen = set()
    for row in samples:
        event = events.get(row.marker_id)
        if not event or row.marker_id in seen:
            raise ValueError("unknown or duplicate marker")
        seen.add(row.marker_id)
        offsets = {o["method"]: o["offset_ms"] for o in event["candidate_offsets"]}
        if (
            row.asset != data["asset"]
            or row.meeting != data["meeting_key"].split(":")[-1]
            or row.revision != fingerprint(data)
            or row.wall_time != event["raw_wall_time"]
            or row.label != event["label"]
            or row.first_marker_ms != offsets.get("first_marker")
            or row.reported_start_ms != offsets.get("reported_start")
        ):
            raise ValueError("review does not match the event revision")
        actual = row.observed_ms
        if actual is not None and actual > duration:
            raise ValueError("observation beyond recording")
        for offset, error in [
            (row.first_marker_ms, row.error_ms),
            (row.reported_start_ms, row.reported_error_ms),
        ]:
            if error != (None if actual is None else offset - actual):
                raise ValueError("invalid signed error")


def stats(samples):
    result = {}
    for method, key in [("first_marker", "error_ms"), ("reported_start", "reported_error_ms")]:
        errors = [abs(getattr(r, key)) for r in samples if r.observed_ms is not None]
        if errors:
            result[method] = {
                "n": len(errors),
                "median_absolute_ms": median(errors),
                "max_absolute_ms": max(errors),
            }
    return result


def divide(data, transcript, samples):
    duration = transcript.duration_ms
    if (
        not duration
        or transcript.coverage.caption_status != "complete"
        or transcript.revision != data["transcript_revision"]
    ):
        raise ValueError("requires matching complete transcript with duration")
    validate_samples(data, samples, duration)
    reliable = [r for r in samples if r.confidence == "high" and r.error_ms is not None]
    events = data["events"]
    measured = stats(samples)
    report = {
        "statistics": measured,
        "high_confidence": stats(reliable),
        "samples": [r.model_dump() for r in samples],
        "sections": [],
        "method": None,
    }
    if (
        len(reliable) < 2
        or measured["first_marker"]["max_absolute_ms"] > EDGE_MS
        or measured["first_marker"]["median_absolute_ms"]
        >= measured["reported_start"]["median_absolute_ms"]
        or events[0]["type"] != "opening"
        or len(events) != len(data["proceedings"])
    ):
        return report
    starts = [
        next(o["offset_ms"] for o in e["candidate_offsets"] if o["method"] == "first_marker")
        for e in events
    ]
    if (
        starts[0] != 0
        or starts[-1] >= duration
        or any(a >= b for a, b in itertools.pairwise(starts))
    ):
        return report
    report["method"] = "first_marker"
    report["edge_ms"] = EDGE_MS
    for i, (event, span) in enumerate(zip(events, data["proceedings"], strict=True)):
        start = starts[i]
        end = starts[i + 1] if i + 1 < len(starts) else duration
        # Assign each cue once by onset. Edge cues remain readable but are not
        # safe evidence for automated bill-specific summaries.
        cues = [c for c in transcript.cues if start <= c.start_ms < end]
        edge = [c.cue_id for c in cues if c.start_ms < start + EDGE_MS or c.end_ms > end - EDGE_MS]
        section = Proceeding.model_validate(
            span
            | {
                "start_ms": start,
                "end_ms": end,
                "alignment_status": "estimated",
                "evidence": [*span["evidence"], "first_marker", samples[0].revision],
            }
        )
        report["sections"].append(
            {
                "proceeding": section.model_dump(),
                "label": event["label"],
                "cue_ids": [c.cue_id for c in cues],
                "boundary_cue_ids": edge,
            }
        )
    return report


def align(root, path):
    rows = TypeAdapter(list[Observation]).validate_json(path.read_bytes())
    if not rows:
        raise ValueError("empty review")
    groups = defaultdict(list)
    for row in rows:
        if uuid(row.asset) != row.asset:
            raise ValueError("invalid asset")
        groups[row.asset, row.revision].append(row)
    pending = []
    for (asset, revision), samples in groups.items():
        folders = [
            p.parent
            for p in (root / "recordings" / asset / "events").glob("*/current.json")
            if json.loads(p.read_bytes())["revision"] == revision
        ]
        if len(folders) != 1:
            raise ValueError("missing or stale event revision")
        folder = folders[0]
        data = json.loads((folder / (revision + ".json")).read_bytes())
        t = verify(root, asset, data["transcript_revision"])
        report = divide(data, t, samples)
        pending.append((folder / "alignment" / revision, report))
    for dest, report in pending:
        key = fingerprint(report)
        write(dest / (key + ".json"), canonical(report).encode())
        write(
            dest / "current.json", canonical({"revision": key, "method": report["method"]}).encode()
        )
    return {
        "statistics": stats(rows),
        "high_confidence": stats([r for r in rows if r.confidence == "high"]),
        "recordings": len(pending),
        "sections": sum(len(r["sections"]) for _, r in pending),
        "bill_sections": sum(
            bool(s["proceeding"]["bill_refs"]) for _, r in pending for s in r["sections"]
        ),
    }


def navigation(root, path):
    """Render the exact reviewed sections with their unmodified caption text."""
    from html import escape

    from .captions import stamp
    from .models import Transcript
    from .verify import revision_dir

    pages: list[tuple[str, str]] = []
    for row in TypeAdapter(list[Observation]).validate_json(path.read_bytes()):
        if any(asset == row.asset for asset, _ in pages):
            continue
        if uuid(row.asset) != row.asset:
            raise ValueError("invalid asset")
        for pointer in (root / "recordings" / row.asset / "events").glob("*/current.json"):
            if json.loads(pointer.read_bytes())["revision"] != row.revision:
                continue
            folder = pointer.parent / "alignment" / row.revision
            key = json.loads((folder / "current.json").read_bytes())["revision"]
            data = json.loads((folder / (key + ".json")).read_bytes())
            if not data["sections"]:
                continue
            revision = data["sections"][0]["proceeding"]["transcript_revision"]
            t = Transcript.model_validate_json(
                (revision_dir(root, row.asset, revision) / "transcript.json").read_bytes()
            )
            cues = {c.cue_id: c for c in t.cues}
            parts = [f"<h2>Meeting {escape(row.meeting)}</h2>"]
            for section in data["sections"]:
                start = stamp(section["proceeding"]["start_ms"])[:8]
                link = f"https://streaming-video.legmt.gov/browse/item/{row.asset}?videoPlayback=true&amp;timeCode={start}"
                parts.append(
                    f'<details><summary>{start} · {escape(section["label"])}</summary><a href="{link}" target="_blank" rel="noopener noreferrer">Open recording ↗</a>'
                )
                for cid in section["cue_ids"]:
                    cue = cues[cid]
                    flag = "edge" if cid in section["boundary_cue_ids"] else "body"
                    parts.append(
                        f'<p class="{flag}"><time>{stamp(cue.start_ms)}</time> {escape(cue.text)}</p>'
                    )
                parts.append("</details>")
            pages.append((row.asset, "".join(parts)))
    output = root / "sections.html"
    write(
        output,
        (
            """<!doctype html><html lang="en"><meta charset="utf-8"><title>Reviewed meeting sections</title>
    <style>body{max-width:900px;margin:auto;padding:2rem;font:17px/1.55 system-ui;color:#18373b}
    details{border-top:1px solid #ccd7d5;padding:.6rem}summary{cursor:pointer}p{margin:.3rem}
    time{font:14px monospace;color:#526862}.edge{background:#fff1c8}a{color:#10645b}</style>
    <h1>Reviewed meeting sections</h1><p>Historical fixtures · Private evaluation</p>
    <p>Expand a heading to read the original automated captions. Times are estimated from official markers.
    Yellow marks captions close to a boundary. Some may belong to the adjacent discussion.</p>"""
            + "".join(html for _, html in pages)
            + "</html>"
        ).encode(),
    )
    return output
