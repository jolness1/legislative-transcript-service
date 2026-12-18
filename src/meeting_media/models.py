"""Versioned interchange types, independent of the upstream API payloads."""

import json
from datetime import UTC
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    Field,
    HttpUrl,
    NonNegativeInt,
    PositiveInt,
    model_validator,
)

Instant = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(UTC))]
Alignment = Literal["verified", "estimated", "uncertain", "unavailable"]
Caption = Literal["pending", "complete", "partial", "unavailable", "failed"]
Association = Literal["scheduled_only", "inferred", "official", "reviewed", "rejected", "unknown"]
Milliseconds = NonNegativeInt


class Versioned(BaseModel):
    schema_version: Literal["1.0"] = "1.0"


class Recording(BaseModel):
    recording_key: str
    meeting_key: str | None
    asset_uuid: UUID | None
    stream_item_uuid: UUID
    source_video_url: HttpUrl
    duration_ms: Milliseconds | None
    archive_status: Literal[
        "scheduled",
        "live",
        "end_candidate",
        "archive_pending",
        "archive_listed",
        "excluded",
        "needs_review",
        "unavailable",
        "unknown",
    ]
    caption_status: Caption
    observed_at: Instant


class Upstream(BaseModel):
    meeting_id: PositiveInt
    session_id: PositiveInt | None
    legislature_id: PositiveInt | None
    room: str | None = None
    scheduled_raw: str | None = None
    timezone: str = "America/Denver"


class Meeting(Versioned):
    meeting_key: str
    source: str
    coverage: str
    upstream: Upstream
    committee_code: str
    title: str
    meeting_kind: Literal["standing", "nonstanding"]
    scheduled_at: Instant | None
    recordings: list[Recording]
    updated_at: Instant
    status: str


class Interval(BaseModel):
    start_ms: Milliseconds | None
    end_ms: Milliseconds | None

    @model_validator(mode="after")
    def ordered(self):
        if self.start_ms is not None and self.end_ms is not None and self.end_ms <= self.start_ms:
            raise ValueError("empty or reversed interval")
        return self


class Speaker(BaseModel):
    cluster_id: str | None
    name: str | None
    attribution_status: str
    method: str
    evidence: list[str]


class SourceRef(BaseModel):
    identifier: str | None = None
    settings: str | None = None
    local_start_ms: Milliseconds | None = None
    local_end_ms: Milliseconds | None = None
    blob_sha256: str
    segment_sequence: NonNegativeInt | None = None
    cue_index: NonNegativeInt


class Cue(Interval):
    cue_id: str
    start_ms: Milliseconds
    end_ms: Milliseconds
    text: str
    speaker: Speaker | None
    source_refs: list[SourceRef] = Field(min_length=1)


class Coverage(BaseModel):
    expected_segments: NonNegativeInt | None
    downloaded_segments: NonNegativeInt
    parsed_segments: NonNegativeInt
    failed_segments: NonNegativeInt
    caption_status: Caption
    gaps: list[Interval]
    note: str

    @model_validator(mode="after")
    def consistent(self):
        if self.caption_status == "complete" and (
            not self.expected_segments
            or self.failed_segments
            or self.expected_segments != self.downloaded_segments
            or self.parsed_segments != self.expected_segments
        ):
            raise ValueError("incomplete source files")
        return self


class Transcript(Versioned):
    recording_key: str
    revision: str
    source_kind: str
    language: str
    duration_ms: Milliseconds | None
    timeline_status: Alignment
    coverage: Coverage
    cues: list[Cue]
    provenance: dict[str, str]
    created_at: Instant


class BillRef(BaseModel):
    session_id: PositiveInt
    bill_id: PositiveInt


class Offset(BaseModel):
    offset_ms: int | None
    method: str
    evidence: list[str]


class Event(BaseModel):
    event_key: str
    recording_key: str
    official_marker_id: PositiveInt | None
    raw_wall_time: str | None
    type: str
    label: str
    bill_refs: list[BillRef]
    candidate_offsets: list[Offset]
    alignment_status: Alignment
    evidence: list[str]


class Entry(Interval):
    proceeding_key: str
    meeting_key: str
    recording_key: str
    kind: str
    association_status: Association
    alignment_status: Alignment


class Proceeding(Entry):
    bill_refs: list[BillRef]
    evidence: list[str]
    transcript_revision: str


class Claim(BaseModel):
    text: str
    kind: Literal[
        "testimony_claim", "argument", "procedural_fact", "official_action", "uncertainty"
    ]
    cue_ids: list[str]
    metadata_refs: list[str] = []

    @model_validator(mode="after")
    def supported(self):
        if not self.cue_ids and not self.metadata_refs:
            raise ValueError("missing evidence")
        return self


class Summary(Versioned):
    summary_key: str
    proceeding_key: str | None = None
    recording_key: str | None = None
    transcript_revision: str
    context_revision: str
    prompt_version: str
    model: str
    claims: list[Claim]
    uncertainties: list[str]
    review_status: Literal["not_reviewed", "approved", "rejected", "revoked"]
    created_at: Instant

    @model_validator(mode="after")
    def targeted(self):
        if not self.recording_key and not self.proceeding_key:
            raise ValueError("summary target required")
        return self


class PublicEntry(Entry):
    association_status: Literal["official", "reviewed"]
    manifest_path: str
    summary_path: str | None
    source_video_url: HttpUrl


class BillIndex(Versioned, BillRef):
    updated_at: Instant
    proceedings: list[PublicEntry]


class Artifact(BaseModel):
    path: str
    sha256: str = Field(pattern="^[a-f0-9]{64}$")
    media_type: str
    size: NonNegativeInt


class MeetingManifest(Versioned):
    meeting_key: str
    revision: str
    updated_at: Instant
    artifacts: list[Artifact]
    status: str


def schemas():
    return {
        model.__name__: model.model_json_schema()
        for model in (
            Meeting,
            Recording,
            Transcript,
            Cue,
            Event,
            Proceeding,
            Summary,
            BillIndex,
            MeetingManifest,
        )
    }


if __name__ == "__main__":
    for name, schema in schemas().items():
        Path(f"schemas/{name}.json").write_text(json.dumps(schema, indent=2) + "\n")
