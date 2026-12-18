"""Inspect the private export, raw caption hashes and normalized rendering."""

import json
import re
from contextlib import closing

from .captions import parse_vtt, render
from .ingest import fingerprint, write
from .models import Transcript
from .montana import uuid
from .store import connect, digest


def revision_dir(root, asset, revision):
    if uuid(asset) != asset or not re.fullmatch("[a-f0-9]{64}", revision):
        raise ValueError("invalid recording revision")
    return root / "recordings" / asset / "revisions" / revision


def verify(root, asset, revision):
    folder = revision_dir(root, asset, revision)
    raw = (folder / "transcript.json").read_bytes()
    result = Transcript.model_validate_json(raw)
    files = json.loads((folder / "files.json").read_bytes())
    coverage = result.coverage
    finite = coverage.expected_segments is not None
    expected = fingerprint(
        [result.provenance["parser_version"], asset, result.provenance["input_hash"], finite, files]
    )
    if (
        result.recording_key != "mtleg:asset:" + asset
        or result.revision != revision
        or expected != revision
    ):
        raise ValueError("revision mismatch")
    if render(result.cues).encode() != (folder / "transcript.vtt").read_bytes():
        raise ValueError("rendered VTT mismatch")
    if len({cue.cue_id for cue in result.cues}) != len(result.cues):
        raise ValueError("duplicate cue ID")
    sources = {}
    failed = 0
    for info in files:
        failed += int("error" in info)
        if sha := info.get("sha256"):
            if not re.fullmatch("[a-f0-9]{64}", sha):
                raise ValueError("invalid blob hash")
            data = (root / "blobs" / sha).read_bytes()
            if digest(data) != sha:
                raise ValueError("damaged caption blob")
            try:
                _, lines, _errors = parse_vtt(data)
            except ValueError:
                if "error" not in info:
                    raise
                lines = []
            sources[info["sequence"]] = (sha, {line.index: line for line in lines})
    if (
        len(sources) != coverage.downloaded_segments
        or failed != coverage.failed_segments
        or len(files) - failed != coverage.parsed_segments
        or (finite and len(files) != coverage.expected_segments)
    ):
        raise ValueError("file totals mismatch")
    for cue in result.cues:
        for ref in cue.source_refs:
            sha, lines = sources[ref.segment_sequence]
            line = lines[ref.cue_index]
            if (
                sha != ref.blob_sha256
                or line.text != cue.text
                or line.start != ref.local_start_ms
                or line.end != ref.local_end_ms
                or line.end - line.start != cue.end_ms - cue.start_ms
            ):
                raise ValueError("cue provenance mismatch")
    with closing(connect(root)) as db, db:
        db.execute("INSERT OR IGNORE INTO media_assets VALUES(?)", (asset,))
        db.execute(
            "INSERT OR IGNORE INTO transcript_revisions VALUES(?,?,?,?,?,?,?,?)",
            (
                asset,
                revision,
                result.created_at.isoformat(),
                coverage.caption_status,
                result.timeline_status,
                len(files),
                len(result.cues),
                digest(raw),
            ),
        )
        saved = db.execute(
            "SELECT transcript_hash FROM transcript_revisions WHERE asset=? AND revision=?",
            (asset, revision),
        ).fetchone()
        if saved[0] != digest(raw):
            raise ValueError("transcript checksum changed")
    empty = sum(1 for info in files if "error" not in info and not sources[info["sequence"]][1])
    report = {
        "revision": revision,
        "coverage": coverage.model_dump(),
        "valid_empty_files": empty,
        "cue_count": len(result.cues),
        "duration_ms": result.duration_ms,
        "first_caption_ms": min((cue.start_ms for cue in result.cues), default=None),
        "last_caption_ms": max((cue.end_ms for cue in result.cues), default=None),
        "timeline_status": result.timeline_status,
        "language": result.language,
        "clock_conflicts": sum(bool(f.get("clock_conflict")) for f in files),
        "negative_offsets": sum(len(f.get("negative_offsets", [])) for f in files),
    }
    write(folder / "coverage.json", json.dumps(report, indent=2).encode())
    return result
