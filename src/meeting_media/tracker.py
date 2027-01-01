"""Read-only v1 projections for the Capitol Tracker backend."""

import itertools
import json
from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, NonNegativeInt, PositiveInt

from .alignment import EDGE_MS
from .bill_display import format_bills
from .canonical import eligible, selection
from .ingest import fingerprint
from .models import Alignment, BillRef, Hash, TranscriptRevision, Versioned
from .montana import uuid
from .store import digest

WorkState = Literal[
    "archive_pending", "not_started", "prepared", "processing", "needs_review", "ready"
]


class RecordingRef(BaseModel):
    asset_uuid: UUID
    item_uuid: UUID | None
    state: WorkState
    revision: Hash | None
    source_video_url: str | None


class MeetingInfo(BaseModel):
    meeting_key: str
    meeting_id: int
    session_id: int | None
    legislature_id: int | None
    day: date
    committee_code: str
    title: str
    recordings: list[RecordingRef]


class Meetings(Versioned):
    meetings: list[MeetingInfo]


class Section(BaseModel):
    id: str
    kind: str
    label: str
    bills: list[BillRef]
    start_ms: NonNegativeInt | None
    end_ms: PositiveInt | None
    alignment: Alignment


class Sections(Versioned):
    meeting_key: str
    asset_uuid: UUID
    revision: Hash
    context_revision: Hash
    sections: list[Section]


class Occurrence(Section):
    meeting_key: str
    asset_uuid: UUID
    revision: Hash
    context_revision: Hash


class BillSections(Versioned):
    occurrences: list[Occurrence]


class Turn(BaseModel):
    id: PositiveInt
    start_ms: NonNegativeInt
    end_ms: PositiveInt
    speaker: PositiveInt | None
    text: str
    display_text: str | None
    boundary: bool


class Page(Versioned):
    meeting_key: str
    asset_uuid: UUID
    revision: Hash
    source_kind: Literal["asr_audio"] = "asr_audio"
    editorial_status: Literal["unreviewed"] = "unreviewed"
    public: Literal[False] = False
    section: str | None
    context_revision: Hash | None
    next_after: PositiveInt | None


class SpeakerInfo(BaseModel):
    id: PositiveInt
    name: str | None
    attribution_status: Literal["unknown", "verified"]


class DisplayPage(Page):
    format: Literal["display"] = "display"
    source_video_url: str
    provider: str
    model: str
    duration_ms: PositiveInt
    timeline_status: Alignment
    audio_coverage: Literal["complete"]
    speech_coverage: Literal["unverified"]


class TranscriptPage(DisplayPage):
    speakers: list[SpeakerInfo]
    turns: list[Turn]


class ReviewedSpeaker(SpeakerInfo):
    legislator_id: PositiveInt | None
    role: Literal["senator", "representative"] | None
    district: str | None


class ReviewedPage(DisplayPage):
    attribution: Literal["reviewed"] = "reviewed"
    attribution_revision: Hash
    speakers: list[ReviewedSpeaker]
    turns: list[Turn]


class CompactPage(Page):
    format: Literal["compact"] = "compact"
    boundary_ids: list[PositiveInt]
    turns: list[tuple[PositiveInt, PositiveInt | None, str]]


class Problem(Exception):
    def __init__(self, status, code):
        self.status = status
        self.code = code


def reference(db, settings, asset):
    try:
        row = selection(db, settings, asset)
    except ValueError:
        return RecordingRef(
            asset_uuid=asset,
            item_uuid=None,
            state="archive_pending",
            revision=None,
            source_video_url=None,
        )
    work = db.execute(
        """SELECT w.state,h.revision FROM audio_work w
        LEFT JOIN canonical_heads h ON h.asset=w.asset WHERE w.asset=? AND w.item=?""",
        (asset, row["item"]),
    ).fetchone()
    state: WorkState = "not_started"
    revision = None
    if work:
        if work["state"] == "ready" and work["revision"]:
            state = "ready"
            revision = work["revision"]
        elif work["state"] in ("prepared", "processing"):
            state = work["state"]
        else:
            state = "needs_review"
    return RecordingRef(
        asset_uuid=asset,
        item_uuid=row["item"],
        state=state,
        revision=revision,
        source_video_url="https://streaming-video.legmt.gov/browse/item/"
        + row["item"]
        + "?videoPlayback=true",
    )


def meetings(db, settings, *, day=None, key=None):
    rows = db.execute(
        "SELECT * FROM meetings WHERE day=? OR key=? ORDER BY scheduled_utc,key", (day, key)
    )
    result = []
    for m in rows:
        if not eligible(settings, m):
            continue
        assets = db.execute(
            "SELECT DISTINCT asset FROM meeting_asset_links WHERE meeting=? ORDER BY asset",
            (m["key"],),
        )
        result.append(
            MeetingInfo(
                meeting_key=m["key"],
                meeting_id=m["meeting_id"],
                day=m["day"],
                title=m["title"],
                committee_code=m["code"],
                session_id=m["session_id"],
                legislature_id=m["legislature_id"],
                recordings=[reference(db, settings, a[0]) for a in assets],
            )
        )
    if key and not result:
        raise Problem(404, "meeting_not_found")
    return Meetings(meetings=result)


def load(db, settings, asset, revision=None):
    if not asset or uuid(asset) != asset:
        raise Problem(400, "invalid_asset")
    try:
        meeting = selection(db, settings, asset)
    except ValueError:
        raise Problem(404, "recording_not_found") from None
    ref = reference(db, settings, asset)
    revision = revision or ref.revision
    if not revision:
        raise Problem(409, "transcript_not_ready")
    row = db.execute(
        "SELECT document FROM asr_revisions WHERE asset=? AND revision=?", (asset, revision)
    ).fetchone()
    if not row:
        raise Problem(404, "revision_not_found")
    if digest(row[0].encode()) != revision:
        raise Problem(503, "integrity_error")
    doc = TranscriptRevision.model_validate_json(row[0])
    if (
        str(doc.audio.asset_uuid) != asset
        or doc.audio.item_uuid != ref.item_uuid
        or doc.asr.provider != settings.primary_asr
    ):
        raise Problem(503, "integrity_error")
    return meeting["key"], ref, revision, doc


def navigation(db, key, asset, revision, doc):
    groups = db.execute(
        """SELECT s.* FROM marker_snapshots s JOIN marker_heads h
         USING(meeting,link_id,asset,revision)
         JOIN meeting_asset_links l USING(meeting,link_id,asset)
         WHERE meeting=? AND asset=? ORDER BY link_id""",
        (key, asset),
    ).fetchall()
    sections = []
    for row in groups:
        events = json.loads(row["events"])
        if fingerprint(events) != row["revision"]:
            raise Problem(503, "integrity_error")
        if not events:
            continue
        duration = doc.audio.duration_ms
        offsets = [{v["method"]: v["offset_ms"] for v in e["candidate_offsets"]} for e in events]
        starts = [v.get("first_marker", -1) for v in offsets]
        # No exact seek claim. Withhold ranges if the reviewed opening-clock heuristic fails.
        safe = (
            doc.audio.timeline_status in ("estimated", "verified")
            and events[0]["type"] == "opening"
            and starts[0] == 0
            and all(isinstance(t, int) and 0 <= t < duration for t in starts)
            and all(a < b for a, b in itertools.pairwise(starts))
            and all(
                abs(v.get("reported_start", t) - t) <= EDGE_MS
                for t, v in zip(starts, offsets, strict=True)
            )
        )
        for i, event in enumerate(events):
            section = Section(
                id=f"{row['link_id']}-{event['official_marker_id']}",
                kind=event["type"],
                label=event["label"],
                bills=event["bill_refs"],
                start_ms=starts[i] if safe else None,
                end_ms=(starts + [duration])[i + 1] if safe else None,
                alignment="estimated" if safe else "uncertain",
            )
            sections.append(section)
    context = fingerprint(
        [key, asset, revision, [r["revision"] for r in groups], [s.model_dump() for s in sections]]
    )
    return Sections(
        meeting_key=key,
        asset_uuid=asset,
        revision=revision,
        context_revision=context,
        sections=sections,
    )


def bill_sections(db, settings, session, bill):
    result = []
    assets = db.execute(
        """SELECT DISTINCT h.asset FROM marker_heads h JOIN meetings m ON h.meeting=m.key
        JOIN marker_snapshots s USING(meeting,link_id,asset,revision)
        JOIN json_each(s.events) e JOIN json_each(e.value,'$.bill_refs') b
        WHERE m.session_id=? AND json_extract(b.value,'$.bill_id')=? ORDER BY h.asset""",
        (session, bill),
    )
    for row in assets:
        asset = row[0]
        try:
            key, _, rev, doc = load(db, settings, asset)
        except Problem as exc:
            if exc.status in (404, 409):
                continue
            raise
        nav = navigation(db, key, asset, rev, doc)
        for s in nav.sections:
            if any(r.session_id == session and r.bill_id == bill for r in s.bills):
                result.append(
                    Occurrence(
                        **s.model_dump(),
                        asset_uuid=asset,
                        meeting_key=key,
                        revision=rev,
                        context_revision=nav.context_revision,
                    )
                )
    return BillSections(occurrences=result)


def reviewed_mapping(db, settings, key, asset, revision, doc, pin):
    baseline = fingerprint(["anonymous-v1", settings.environment, asset, revision])
    if pin == baseline:
        return baseline, {}
    row = db.execute(
        """
        SELECT r.*,a.input FROM attribution_releases r
        JOIN attribution_runs a ON a.id=r.run
        LEFT JOIN attribution_heads h ON h.asset=r.asset AND h.revision=r.revision
        WHERE r.asset=? AND r.revision=? AND r.id=coalesce(?,h.release)
        AND NOT EXISTS (SELECT 1 FROM attribution_revoked WHERE release=r.id)
        """,
        (asset, revision, pin),
    ).fetchone()
    if row:
        data = json.loads(row["input"])
        mapping = json.loads(row["mapping"])
        if (
            fingerprint(data) != row["run"]
            or fingerprint([row["run"], row["version"], mapping]) != row["id"]
            or [(a["turn"], a["source"]) for a in mapping] != [(t.id, t.speaker) for t in doc.turns]
        ):
            raise Problem(503, "unavailable")
        meeting = selection(db, settings, asset)
        links = [
            r[0]
            for r in db.execute(
                "SELECT link_id FROM meeting_asset_links WHERE meeting=? AND asset=? ORDER BY link_id",
                (key, asset),
            )
        ]
        compatible = (
            data["environment"] == settings.environment
            and data["asset"] == asset
            and data["revision"] == revision
            and data["normalized"] == doc.asr.normalized_hash
            and data["meeting"]["links"] == links
            and all(
                data["meeting"][k] == meeting[k]
                for k in ("key", "session_id", "legislature_id", "day", "kind", "code", "title")
            )
            and data["context_revision"]
            == navigation(db, key, asset, revision, doc).context_revision
        )
        if data["manifest"]:
            m = data["manifest"]
            current = db.execute(
                """SELECT p.roster,p.bills FROM reference_sync s
                JOIN reference_pairs p ON p.id=s.current WHERE s.session=?""",
                (m["session_id"],),
            ).fetchone()
            compatible = (
                compatible
                and current
                and all(current[k] == m[k]["sha256"] for k in ("roster", "bills"))
            )
        if compatible:
            return row["id"], {a["turn"]: a for a in mapping}
    if pin:
        raise Problem(409, "attribution_changed")
    return baseline, {}


def reviewed_speakers(doc, assignments):
    speakers = {}
    for turn in doc.turns:
        a = assignments.get(turn.id, {})
        sid = a.get("speaker", turn.speaker)
        if sid is None:
            continue
        display = a.get("display", {}) if a.get("status") == "verified" else {}
        speakers[sid] = ReviewedSpeaker(
            id=sid,
            name=display.get("name"),
            attribution_status="verified" if display else "unknown",
            legislator_id=display.get("id"),
            role=display.get("role"),
            district=display.get("district"),
        )
    return [speakers[s] for s in sorted(speakers)]


def transcript(
    db,
    settings,
    asset,
    *,
    revision=None,
    after=0,
    limit=None,
    format="display",
    section=None,
    context_revision=None,
    attribution=None,
    attribution_revision=None,
):
    if (
        (after and not revision)
        or (attribution_revision and not revision)
        or (attribution and after and not attribution_revision)
        or bool(section) != bool(context_revision)
        or (section and not revision)
    ):
        raise Problem(400, "pin_revisions")
    key, ref, rev, doc = load(db, settings, asset, revision)
    lo, hi = 0, doc.audio.duration_ms
    if section:
        nav = navigation(db, key, asset, rev, doc)
        if nav.context_revision != context_revision:
            raise Problem(409, "context_changed")
        s = next((s for s in nav.sections if s.id == section), None)
        if not s:
            raise Problem(404, "section_not_found")
        if s.start_ms is None or s.end_ms is None:
            raise Problem(409, "unresolved_bounds")
        lo, hi = s.start_ms, s.end_ms
    assignments: dict = {}
    if attribution:
        attribution_revision, assignments = reviewed_mapping(
            db, settings, key, asset, rev, doc, attribution_revision
        )
    rows = [t for t in doc.turns if t.id > after and lo <= t.start_ms < hi]
    page = rows[:limit]
    edge = {
        t.id for t in page if section and (t.start_ms < lo + EDGE_MS or t.end_ms > hi - EDGE_MS)
    }
    common = {
        "meeting_key": key,
        "asset_uuid": asset,
        "revision": rev,
        "section": section,
        "context_revision": context_revision,
        "next_after": page[-1].id if len(page) < len(rows) else None,
    }
    if format == "compact":
        return CompactPage(
            **common, boundary_ids=sorted(edge), turns=[(t.id, t.speaker, t.text) for t in page]
        )
    turns = []
    for t in page:
        display = format_bills(t.text)
        turns.append(
            Turn(
                id=t.id,
                start_ms=t.start_ms,
                end_ms=t.end_ms,
                speaker=assignments.get(t.id, {}).get("speaker", t.speaker),
                text=t.text,
                display_text=display if display != t.text else None,
                boundary=t.id in edge,
            )
        )
    common.update(
        source_video_url=ref.source_video_url,
        provider=doc.asr.provider,
        model=doc.asr.model,
        duration_ms=doc.audio.duration_ms,
        timeline_status=doc.audio.timeline_status,
        audio_coverage=doc.audio.coverage,
        speech_coverage=doc.speech_coverage,
        turns=turns,
    )
    if attribution:
        return ReviewedPage(
            **common,
            attribution_revision=attribution_revision,
            speakers=reviewed_speakers(doc, assignments),
        )
    return TranscriptPage(
        **common,
        speakers=[
            SpeakerInfo(id=s.speaker_id, name=None, attribution_status="unknown")
            for s in doc.speakers
        ],
    )
