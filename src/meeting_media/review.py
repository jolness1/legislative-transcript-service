"""Private timing evaluation and reversible, recording-relative speech selections."""

import json
import re
from collections import defaultdict
from typing import Literal

from pydantic import BaseModel, ConfigDict, NonNegativeInt, TypeAdapter

from .captions import render
from .ingest import fingerprint, write
from .verify import revision_dir, verify


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Sample(Strict):
    asset: str
    revision: str
    cue_id: str
    caption_ms: NonNegativeInt
    observed_ms: NonNegativeInt | None
    error_ms: int | None
    notes: str


class Omission(Strict):
    first: str
    resume: str | None
    reason: Literal["waiting", "recess", "after_close", "off_air"]
    evidence: str


class Selection(Strict):
    asset: str
    revision: str
    samples: dict[str, Literal["speech", "clipped", "music", "off_air", "unclear"]]
    omit: list[Omission]


def suggest(cues):
    """Flag long sparse runs only near a meeting edge or a spoken break.

    No automatic deletion. The text may also represent quiet testimony, a
    presentation or a failure of the caption service.
    """
    busy = []
    for i, cue in enumerate(cues):
        words = set()
        for j in range(i, len(cues)):
            if cues[j].start_ms - cue.start_ms >= 45000:
                break
            words.update(re.findall(r"\w+", cues[j].text.lower()))
        if len(words) >= 35:
            busy.append(i)
    if not busy:
        return []
    proposals = []
    for left, right in zip([-1, *busy], [*busy, len(cues)], strict=True):
        if right <= left + 1:
            continue
        before = cues[left].end_ms if left >= 0 else 0
        after = cues[right].start_ms if right < len(cues) else cues[-1].end_ms
        if after - before < 120000:
            continue
        context = " ".join(c.text for c in cues[max(0, left - 8) : min(left + 15, right)])
        reason = "waiting" if left < 0 else "after_close" if right == len(cues) else "recess"
        if reason == "recess" and not re.search(
            r"\b(break|recess(?:ed)?|lunch|adjourn)\b", context, re.IGNORECASE
        ):
            continue
        proposals.append(
            {
                "reason": reason,
                "from_ms": before,
                "until_ms": after,
                "first_candidate": cues[left + 1].cue_id,
                "resume_candidate": cues[right].cue_id if right < len(cues) else None,
            }
        )
    return proposals


def evaluate(t, rows, selection):
    indices = {c.cue_id: i for i, c in enumerate(t.cues)}
    if t.recording_key != "mtleg:asset:" + selection.asset or t.revision != selection.revision:
        raise ValueError("selection belongs to a different revision")
    if set(selection.samples) != {r.cue_id for r in rows} or len(rows) != len(selection.samples):
        raise ValueError("missing or duplicate sample classification")
    excluded: set[str] = set()
    omissions = []
    for span in selection.omit:
        start = indices[span.first]
        stop = indices[span.resume] if span.resume is not None else len(indices)
        if stop <= start or not span.evidence.strip():
            raise ValueError("invalid exclusion interval")
        skip = [c.cue_id for c in t.cues[start:stop]]
        if excluded.intersection(skip):
            raise ValueError("overlapping exclusions")
        excluded.update(skip)
        omissions.append(
            span.model_dump()
            | {
                "cue_ids": skip,
                "start_ms": t.cues[start].start_ms,
                "end_ms": t.cues[stop].start_ms if stop < len(indices) else t.duration_ms,
            }
        )
    errors = []
    for row in rows:
        cue = t.cues[indices[row.cue_id]]
        observed = row.observed_ms
        error = None if observed is None else cue.start_ms - observed
        if (
            row.asset != selection.asset
            or row.revision != t.revision
            or row.caption_ms != cue.start_ms
            or row.error_ms != error
            or (observed is not None and t.duration_ms is not None and observed > t.duration_ms)
        ):
            raise ValueError("inconsistent timing sample")
        kind = selection.samples[row.cue_id]
        if kind in ("speech", "clipped") and row.cue_id in excluded:
            raise ValueError("exclusion covers reviewed speech")
        if kind in ("off_air", "music") and row.cue_id not in excluded:
            raise ValueError("reviewed non-proceeding cue remains in selection")
        if kind == "speech":
            if error is None:
                raise ValueError("missing speech onset")
            errors.append(error)
    kept = [c for c in t.cues if c.cue_id not in excluded]
    if not kept:
        raise ValueError("empty selection")
    report = {
        "selection": selection.model_dump(),
        "samples": [r.model_dump() for r in rows],
        "speech_errors_ms": errors,
        "omissions": omissions,
        "source_count": len(t.cues),
        "kept_count": len(kept),
        "status": "provisional",
        "suggestions": suggest(t.cues),
    }
    return report, kept


def apply_review(root, path, decisions):
    groups = defaultdict(list)
    for row in TypeAdapter(list[Sample]).validate_json(path.read_bytes()):
        groups[row.asset, row.revision].append(row)
    outputs = []
    for sel in TypeAdapter(list[Selection]).validate_json(decisions.read_bytes()):
        t = verify(root, sel.asset, sel.revision)
        report, kept = evaluate(t, groups.pop((sel.asset, sel.revision)), sel)
        folder = revision_dir(root, sel.asset, sel.revision) / "reviews" / fingerprint(report)
        outputs.append((folder, report, kept))
    if groups or not outputs:
        raise ValueError("missing decisions")
    for folder, report, kept in outputs:
        write(folder / "review.json", json.dumps(report, indent=2).encode())
        write(folder / "proceedings.vtt", render(kept).encode())
        write(folder / "cues.json", json.dumps([c.model_dump() for c in kept]).encode())
    return outputs
