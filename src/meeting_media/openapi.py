"""Regenerate the Tracker contract with python -m meeting_media.openapi."""

import json
from pathlib import Path

from .analysis import AnalysisPage
from .tracker import BillSections, CompactPage, Meetings, ReviewedPage, Sections, TranscriptPage


def contract():
    schemas = {}
    for model in (
        AnalysisPage,
        Meetings,
        TranscriptPage,
        ReviewedPage,
        CompactPage,
        Sections,
        BillSections,
    ):
        schema = model.model_json_schema(
            mode="serialization", ref_template="#/components/schemas/{model}"
        )
        schemas.update(schema.pop("$defs", {}))
        schemas[model.__name__] = schema
    for entry in schemas.values():
        # All projections serialize explicitly, including null and constant fields.
        entry["required"] = list(entry["properties"])
    schemas["TranscriptPage"]["not"] = {"required": ["attribution_revision"]}
    text = {"type": "string"}
    positive = {"type": "integer", "minimum": 1}
    revision = text | {"pattern": "^[a-f0-9]{64}$"}
    params = {
        "date": text | {"format": "date"},
        "meeting_key": text,
        "asset_uuid": text | {"format": "uuid"},
        "session_id": positive,
        "bill_id": positive,
        "revision": revision,
        "analysis_revision": revision,
        "context_revision": revision,
        "attribution": text | {"enum": ["reviewed"]},
        "attribution_revision": revision,
        "limit": positive | {"maximum": 500},
        "after": positive | {"maximum": 999999999},
        "section": text,
        "format": text | {"enum": ["display", "compact"], "default": "display"},
        "If-None-Match": text,
    }
    paths = {}

    def route(path, op, keys, models, description):
        parameters = []
        for k in [*keys, "If-None-Match"]:
            location = (
                "path" if "{" + k + "}" in path else "header" if k == "If-None-Match" else "query"
            )
            parameters.append(
                {
                    "name": k,
                    "in": location,
                    "required": location == "path" or k == "date",
                    "schema": params[k],
                }
            )
        refs = [{"$ref": "#/components/schemas/" + m.__name__} for m in models]
        body = refs[0] if len(refs) == 1 else {"oneOf": refs}
        responses = {
            "200": {
                "description": "Private response",
                "headers": {"ETag": {"schema": text}},
                "content": {"application/json": {"schema": body}},
            },
            "304": {"description": "Unchanged representation"},
        }
        for code, reason in [
            (400, "Invalid parameters"),
            (401, "Bearer token required"),
            (404, "Unknown or out of scope"),
            (405, "Read only"),
            (409, "Pending or stale context"),
            (503, "Unavailable or corrupt"),
        ]:
            responses[str(code)] = {
                "description": reason,
                "content": {
                    "application/json": {
                        "schema": {
                            "type": "object",
                            "required": ["error"],
                            "properties": {"error": text},
                        }
                    }
                },
            }
        paths[path] = {
            "get": {
                "operationId": op,
                "description": description,
                "parameters": parameters,
                "responses": responses,
            }
        }

    route(
        "/v1/meetings",
        "meetingsForDate",
        ["date"],
        [Meetings],
        "One Montana calendar day, including meetings awaiting recordings.",
    )
    route(
        "/v1/meetings/{meeting_key}",
        "meetingByKey",
        ["meeting_key"],
        [Meetings],
        "One meeting in the meetings array.",
    )
    route(
        "/v1/bills/{session_id}/{bill_id}",
        "billOccurrences",
        ["session_id", "bill_id"],
        [BillSections],
        "Official numeric bill ID. Repeated occurrences remain separate.",
    )
    base = "/v1/recordings/{asset_uuid}/"
    route(
        base + "sections",
        "recordingSections",
        ["asset_uuid", "revision"],
        [Sections],
        "Official navigation. Unknown timing has null bounds.",
    )
    route(
        base + "analysis",
        "recordingAnalysis",
        ["asset_uuid", "revision", "section", "context_revision", "analysis_revision"],
        [AnalysisPage],
        "Latest approved private analysis only. Pin revision with section or any other pin, and context_revision with section. Restart after 409 analysis_changed.",
    )
    route(
        base + "transcript",
        "recordingTranscript",
        [
            "asset_uuid",
            "revision",
            "limit",
            "after",
            "section",
            "context_revision",
            "format",
            "attribution",
            "attribution_revision",
        ],
        [TranscriptPage, CompactPage, ReviewedPage],
        "Omit limit for the full transcript. Supply revision with after. A section requires both revision and context_revision. Reviewed display requires attribution=reviewed. Pin revision and attribution_revision for subsequent pages. Restart on 409 attribution_changed. Compact rejects attribution parameters. Compact rows are [turn ID, speaker ID or null, text].",
    )
    return {
        "openapi": "3.1.0",
        "info": {"title": "Private legislative transcripts", "version": "1.0.0"},
        "servers": [{"url": "http://127.0.0.1:8765"}],
        "security": [{"bearer": []}],
        "components": {
            "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}},
            "schemas": schemas,
        },
        "paths": paths,
    }


if __name__ == "__main__":
    Path("docs/openapi.json").write_text(json.dumps(contract(), indent=2) + "\n")
