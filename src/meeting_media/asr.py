"""Offline planning and provider-specific, single-submit batch adapters."""

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from .ingest import fingerprint


@dataclass(frozen=True)
class Input:
    asset: str
    source_hash: str
    path: Path
    audio_hash: str
    start_ms: int
    duration_ms: int
    channels: int

    @property
    def identity(self):
        return {
            "asset": self.asset,
            "source_hash": self.source_hash,
            "audio_hash": self.audio_hash,
            "start_ms": self.start_ms,
            "duration_ms": self.duration_ms,
            "channels": self.channels,
        }


class Adapter(Protocol):
    def upload(self, http: httpx.Client, key: str, audio: Input) -> str | None: ...
    def submit(
        self, http: httpx.Client, key: str, audio: Input, upload: str | None, settings: dict
    ) -> httpx.Response: ...
    def poll(self, http: httpx.Client, key: str, job: str) -> httpx.Response: ...


class SyncBatch:
    def upload(self, http, key, audio):
        return None

    def poll(self, http, key, job):
        raise ValueError("synchronous adapter cannot poll")


class Assembly:
    base = "https://api.assemblyai.com/v2"

    def upload(self, http, key, audio):
        with audio.path.open("rb") as f:
            response = http.post(
                self.base + "/upload",
                headers={
                    "authorization": key,
                    "content-type": "application/octet-stream",
                    "content-length": str(audio.path.stat().st_size),
                },
                content=f,
            )
        response.raise_for_status()
        return response.json()["upload_url"]

    def submit(self, http, key, audio, upload, settings):
        return http.post(
            self.base + "/transcript",
            headers={"authorization": key},
            json=settings | {"audio_url": upload},
        )

    def poll(self, http, key, job):
        if not re.fullmatch("[a-zA-Z0-9_-]+", job):
            raise ValueError("invalid remote job")
        return http.get(self.base + "/transcript/" + job, headers={"authorization": key})


def mime(audio):
    return "audio/mp4" if audio.path.suffix == ".m4a" else "audio/flac"


class Eleven(SyncBatch):
    def submit(self, http, key, audio, upload, settings):
        with audio.path.open("rb") as f:
            return http.post(
                "https://api.elevenlabs.io/v1/speech-to-text",
                headers={"xi-api-key": key},
                files={"file": ("sample" + audio.path.suffix, f, mime(audio))},
                data=settings,
            )


class Deepgram(SyncBatch):
    def submit(self, http, key, audio, upload, settings):
        with audio.path.open("rb") as f:
            return http.post(
                "https://api.deepgram.com/v1/listen",
                headers={
                    "Authorization": "Token " + key,
                    "content-type": mime(audio),
                    "content-length": str(audio.path.stat().st_size),
                },
                params=settings,
                content=f,
            )


@dataclass(frozen=True)
class Provider:
    adapter: Adapter
    model: str
    options: dict
    cents: int
    max_bytes: int
    max_hours: int
    speaker_cap: int | None = None


PROVIDERS = {
    "assemblyai": Provider(
        Assembly(),
        "assemblyai-stt-3-7",
        {
            "speech_models": ["assemblyai-stt-3-7"],
            "speaker_labels": True,
            "language_code": "en",
            "format_text": False,
            "disfluencies": True,
        },
        23,
        2200000000,
        10,
    ),
    "elevenlabs": Provider(
        Eleven(),
        "scribe_v3",
        {
            "model_id": "scribe_v3",
            "language_code": "eng",
            "diarize": "true",
            "timestamps_granularity": "word",
            "no_verbatim": "false",
            "numbers_format": "words",
            "tag_audio_events": "true",
            "use_speaker_library": "false",
        },
        20,
        3000000000,
        10,
        32,
    ),
    "deepgram": Provider(
        Deepgram(),
        "nova-3",
        {
            "model": "nova-3",
            "diarize_model": "v2",
            "language": "en",
            "filler_words": "true",
            "numerals": "false",
            "smart_format": "false",
            "punctuate": "true",
        },
        41,
        2000000000,
        10,
    ),
}


def plan(audio: Input, name: str):
    p = PROVIDERS[name]
    size = audio.path.stat().st_size
    if not (
        audio.path.suffix in (".m4a", ".flac")
        and 0 < size <= p.max_bytes
        and 1000 <= audio.duration_ms <= p.max_hours * 3600000
        and audio.channels in (1, 2)
    ):
        raise ValueError("unsupported audio size, duration, format or channel count")
    config = {"provider": name, "model": p.model, "options": p.options}
    job = fingerprint([audio.identity, config])
    hours = audio.duration_ms * audio.channels / 3600000
    return (
        audio.identity
        | config
        | {
            "job": job,
            "config_hash": fingerprint(config),
            "bytes": size,
            "speaker_cap": p.speaker_cap,
            "billable_hours": hours,
            "usd_per_hour": p.cents / 100,
            "estimated_micros": math.ceil(hours * p.cents * 10000),
        }
    )


def normalize(info, raw):
    """Use integer recording-relative milliseconds, never infer identities."""
    data = json.loads(raw)
    name = info["provider"]
    scale = 1000
    degraded = False
    if name == "deepgram":
        rows = data["results"]["channels"][0]["alternatives"][0]["words"]
    elif name == "assemblyai":
        if data.get("status") != "completed":
            raise ValueError("incomplete response")
        scale = 1
        rows = data.get("words") or []
        if not rows and data.get("utterances"):
            rows = data["utterances"]
            degraded = True
    else:
        rows = data["words"]
    units = []
    events = []
    previous = -1
    for index, r in enumerate(rows):
        if r.get("type") == "spacing":
            continue
        start = round(r["start"] * scale)
        end = round(r["end"] * scale)
        # Deepgram can extend the final word past the exact source boundary.
        reported_end = end
        if (
            name == "deepgram"
            and index == len(rows) - 1
            and data.get("metadata", {}).get("duration") == info["duration_ms"] / 1000
            and start < info["duration_ms"] < end <= info["duration_ms"] + 2000
        ):
            end = info["duration_ms"]
        # Preserve both words at a small overlapping Deepgram segment boundary.
        reported_start = start
        if (
            name == "deepgram"
            and index > 0
            and 0 <= start < previous < end
            and previous - start <= 100
            and rows[index - 1].get("word") == r.get("word")
            and r.get("word")
            and rows[index - 1].get("speaker") == r.get("speaker")
            and data.get("metadata", {}).get("duration") == info["duration_ms"] / 1000
        ):
            start = previous
        if not 0 <= start <= end <= info["duration_ms"] or start < previous:
            raise ValueError("invalid or unordered offsets")
        label = r.get("speaker", r.get("speaker_id"))
        if label in ("", None, -1, "unknown"):
            label = None
        text = r.get("punctuated_word") or r.get("word") or r.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty word")
        for field in ("confidence", "speaker_confidence"):
            if r.get(field) is not None and not 0 <= r[field] <= 1:
                raise ValueError("invalid confidence")
        word = {
            "start_ms": info["start_ms"] + start,
            "end_ms": info["start_ms"] + end,
            "text": text,
            "cluster": f"{info['asset']}:{info['job']}:{info['start_ms']}:{label}"
            if label is not None
            else None,
            "confidence": r.get("confidence"),
            "speaker_confidence": r.get("speaker_confidence"),
        }
        if reported_start != start:
            word["reported_start_ms"] = info["start_ms"] + reported_start
        if reported_end != end:
            word["reported_end_ms"] = info["start_ms"] + reported_end
        if r.get("type") == "audio_event":
            events.append(word)
        else:
            previous = start
            units.append(word)
    if not units and not events:
        raise ValueError("no timed result")
    turns: list[dict] = []
    for i, w in enumerate(units):
        if (
            not turns
            or degraded
            or w["cluster"] != turns[-1]["cluster"]
            or w["start_ms"] - turns[-1]["end_ms"] > 1300
            or w["start_ms"] - turns[-1]["start_ms"] >= 10000
        ):
            turns.append(
                {
                    "cluster": w["cluster"],
                    "start_ms": w["start_ms"],
                    "end_ms": w["end_ms"],
                    "refs": [],
                    "text": "",
                }
            )
        turn = turns[-1]
        turn["end_ms"] = max(turn["end_ms"], w["end_ms"])
        turn["text"] = (turn["text"] + " " + w["text"]).strip()
        turn["refs"].append(i)
    return {
        "source_kind": "asr_audio",
        "timing": "utterance_only" if degraded else "word",
        "units": units,
        "turns": turns,
        "events": events,
        "request": info,
        "editorial_status": "unreviewed",
    }
