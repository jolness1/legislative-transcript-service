"""Select full-archive ElevenLabs evidence. No discovery or API read submits audio."""

import asyncio
import fcntl
import json
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

import httpx

from . import audio, trials
from .asr import Input, normalize, plan
from .ingest import Missing, checked, fingerprint
from .models import ASRJob, AttributionEvidence, AudioManifest, AudioTurn, TranscriptRevision
from .montana import EXCLUDED, STREAM, listing_date, uuid
from .store import canonical, digest


def eligible(settings, meeting):
    if (
        meeting["status"] in ("excluded", "cancelled", "canceled")
        or meeting["coverage"] == "historical"
    ):
        return False
    day = date.fromisoformat(meeting["day"])
    try:
        settings.check(day, 3)
    except ValueError:
        return False
    if meeting["kind"] == "standing":
        return meeting["session_id"] == 3 and day.year == 2027
    return meeting["legislature_id"] is not None and meeting["code"] in settings.nonstanding_codes


def selection(db, settings, asset):
    if not asset or uuid(asset) != asset:
        raise ValueError("invalid asset UUID")
    rows = db.execute(
        """SELECT DISTINCT m.*,i.id AS item,i.state AS archive_state
        FROM meetings m JOIN meeting_asset_links l ON m.key=l.meeting
        JOIN item_assets a ON a.asset=l.asset JOIN stream_items i ON i.id=a.item AND i.asset=a.asset
        WHERE l.asset=? AND (i.day=m.day OR (m.kind='standing' AND i.day IS NULL)) AND (i.code IS NULL OR i.code=m.code)""",
        (asset,),
    ).fetchall()
    if (
        len(rows) != 1
        or not eligible(settings, rows[0])
        or rows[0]["archive_state"] != "archive_listed"
    ):
        raise ValueError("requires one eligible official archive and meeting")
    return rows[0]


@dataclass(frozen=True)
class Archive:
    folder: Path
    duration: float | None


async def fetch_archive(settings, meeting, asset, fetch, progress):
    row = json.loads(await fetch.request(STREAM + "/item/" + meeting["item"], None))
    video = row.get("video") or {}
    title = row.get("title") or ""
    code = (row.get("committee") or {}).get("description")
    duration = row.get("duration")
    if (
        uuid(row.get("itemId")) != meeting["item"]
        or uuid(video.get("assetId")) != asset
        or video.get("liveOutputStatus") == 1
        or not video.get("fullHlsUrl")
        or EXCLUDED.search(title)
        or (
            listing_date(title) != date.fromisoformat(meeting["day"])
            and (listing_date(title) is not None or meeting["kind"] == "nonstanding")
        )
        or (code and code != meeting["code"])
        or (meeting["kind"] == "nonstanding" and code != meeting["code"])
        or (
            duration is not None
            and (not isinstance(duration, (float, int)) or not 0 < duration <= 36000)
        )
    ):
        raise Missing("archive pending or metadata mismatch")
    master = video["fullHlsUrl"]
    checked(master)
    folder = settings.root / "audio" / asset
    folder.mkdir(parents=True, exist_ok=True)
    base, cache, entries, init = await audio.collect(
        Archive(folder, duration), master, fetch, progress
    )
    path, config, length = await asyncio.to_thread(audio.assemble, folder, cache, entries, init)
    return base | {
        "asset": asset,
        "item": meeting["item"],
        "file": path.name,
        "config": config,
        "audio_hash": path.stem,
        "duration_ms": length,
        "coverage": "complete",
        "timeline": "estimated",
        "segments": entries,
    }


async def capture(settings, meeting, asset, progress):
    if settings.environment == "fixtures":
        raise ValueError("fixtures are offline")
    audio.ROOT.mkdir(parents=True, exist_ok=True)
    with (audio.ROOT / "source.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        async with httpx.AsyncClient(timeout=25, trust_env=False) as http, asyncio.timeout(5400):
            fetch = audio.Network(http)
            fetch.total_limit = 12 * 1024**3
            for attempt in range(2):
                try:
                    return await fetch_archive(settings, meeting, asset, fetch, progress)
                except Missing as exc:
                    if attempt or not any(s in str(exc) for s in ("HTTP 403", "HTTP 401")):
                        raise
                    fetch.blocked = False
    raise Missing("archive unavailable")


def now():
    return datetime.now(UTC).isoformat()


def register(db, settings, asset, manifest):
    meeting = selection(db, settings, asset)
    if (
        manifest["asset"] != asset
        or manifest["item"] != meeting["item"]
        or manifest["coverage"] != "complete"
        or not manifest["segments"]
    ):
        raise ValueError("incomplete or unrelated audio")
    cursor = 0
    for segment in manifest["segments"]:
        if segment["start_ms"] != cursor or segment["end_ms"] <= cursor or segment["epoch"] != 0:
            raise ValueError("invalid archive timeline")
        cursor = segment["end_ms"]
    if abs(cursor - manifest["duration_ms"]) > max(120, min(1000, cursor * 0.001)):
        raise ValueError("archive duration mismatch")
    revision = fingerprint(manifest)
    with db:
        db.execute(
            "INSERT OR IGNORE INTO archive_audio VALUES(?,?,?)",
            (asset, revision, canonical(manifest)),
        )
        db.execute(
            """INSERT INTO audio_work(asset,item,manifest_revision,state,updated)
           VALUES(?,?,?,'prepared',?) ON CONFLICT(asset) DO UPDATE SET
           item=excluded.item,manifest_revision=excluded.manifest_revision,job=NULL,
           state='prepared',updated=excluded.updated,error=NULL
           WHERE audio_work.manifest_revision IS NOT excluded.manifest_revision""",
            (asset, meeting["item"], revision, now()),
        )
    return revision


def prepared(db, settings, asset):
    meeting = selection(db, settings, asset)
    row = db.execute(
        """SELECT * FROM audio_work w JOIN archive_audio a
        ON a.asset=w.asset AND a.revision=w.manifest_revision WHERE w.asset=?""",
        (asset,),
    ).fetchone()
    if not row or row["item"] != meeting["item"]:
        raise ValueError("prepare this archive first")
    m = json.loads(row["manifest"])
    h = m["audio_hash"]
    if (
        fingerprint(m) != row["revision"]
        or m["coverage"] != "complete"
        or m["asset"] != asset
        or m["item"] != meeting["item"]
        or m["file"] not in (h + ".m4a", h + ".flac")
        or len(h) != 64
        or not h.isalnum()
    ):
        raise ValueError("invalid manifest")
    path = settings.root / "audio" / asset / m["file"]
    if audio.sha(path) != h:
        raise ValueError("audio checksum mismatch")
    return Input(asset, h, path, h, 0, m["duration_ms"], m["config"]["channels"]), m


def document(manifest, job, raw):
    """Rebuild from unchanged provider bytes, never a review export or a caption."""
    req = json.loads(job["request"])
    if (
        job["state"] != "complete"
        or digest(raw) != job["raw_hash"]
        or req["provider"] != "elevenlabs"
        or req["asset"] != manifest["asset"]
        or req["audio_hash"] != manifest["audio_hash"]
        or req["start_ms"] != 0
        or req["duration_ms"] != manifest["duration_ms"]
    ):
        raise ValueError("unverified ASR evidence")
    normalized = normalize(req, raw)
    response = json.loads(raw)
    duration = response.get("audio_duration_secs")
    if (
        not isinstance(duration, (float, int))
        or not abs(duration * 1000 - req["duration_ms"]) <= 1000
    ):
        raise ValueError("provider duration mismatch")
    if "text" in response and "".join(response["text"].split()) != "".join(
        "".join(w["text"].split()) for w in response["words"]
    ):
        raise ValueError("untimed text or incomplete provider output")
    if any(
        w["type"] not in ("spacing", "word", "audio_event")
        or (w["type"] == "spacing" and w["text"].strip())
        for w in response["words"]
    ):
        raise ValueError("unknown provider word type")
    normalized.update(raw_hash=job["raw_hash"], provider_id=job["remote"])
    if not normalized["units"]:
        raise ValueError("no timed speech")
    # Preserve every word in order. The raw run retains spacing and non-speech events.
    speakers: dict[str, int] = {}
    turns: list[AudioTurn] = []
    for i, w in enumerate(normalized["units"]):
        # Keep point timestamps in the evidence and allow one millisecond for display.
        end = max(w["start_ms"] + 1, w["end_ms"])
        label = w["cluster"]
        speaker = speakers.setdefault(label, len(speakers) + 1) if label else None
        previous = turns[-1] if turns else None
        if (
            previous
            and previous.speaker == speaker
            and w["start_ms"] - previous.end_ms <= 1300
            and w["start_ms"] - previous.start_ms < 30000
            and len(previous.text) < 600
        ):
            previous.end_ms = max(previous.end_ms, end)
            previous.text += " " + w["text"]
            previous.word_count += 1
        else:
            turns.append(
                AudioTurn(
                    id=len(turns) + 1,
                    speaker=speaker,
                    start_ms=w["start_ms"],
                    end_ms=end,
                    text=w["text"],
                    first_word=i,
                    word_count=1,
                )
            )
    return TranscriptRevision(
        recording_key="mtleg:asset:" + req["asset"],
        audio=AudioManifest(
            asset_uuid=req["asset"],
            item_uuid=manifest["item"],
            audio_hash=req["audio_hash"],
            manifest_revision=fingerprint(manifest),
            duration_ms=req["duration_ms"],
            channels=req["channels"],
            coverage=manifest["coverage"],
            timeline_status=manifest["timeline"],
        ),
        asr=ASRJob(
            job=job["job"],
            provider=req["provider"],
            model=req["model"],
            config_hash=req["config_hash"],
            raw_hash=job["raw_hash"],
            normalized_hash=fingerprint(normalized),
            provider_id=job["remote"],
            completed_at=datetime.fromtimestamp(job["completed"], UTC),
        ),
        speakers=[AttributionEvidence(speaker_id=n, cluster_id=k) for k, n in speakers.items()],
        turns=turns,
        gaps=[],
    )


def promote(db, settings, asset):
    source, manifest = prepared(db, settings, asset)
    req = plan(source, settings.primary_asr)
    root = settings.root / "asr"
    with closing(trials.connect_trials(root)) as ledger:
        row = trials.lookup(ledger, req["job"])
    if not row or row["state"] != "complete":
        raise ValueError("no matching completed job")
    saved = json.loads(row["request"])
    if any(
        saved[k] != req[k]
        for k in (
            "job",
            "asset",
            "audio_hash",
            "config_hash",
            "options",
            "model",
            "provider",
            "duration_ms",
            "start_ms",
            "channels",
        )
    ):
        raise ValueError("no matching completed job")
    folder = root / "runs" / row["job"]
    raw = (folder / (row["raw_hash"] + ".json")).read_bytes()
    doc = document(manifest, row, raw)
    if audio.sha(folder / "normalized.json") != doc.asr.normalized_hash:
        raise ValueError("normalized evidence checksum mismatch")
    payload = canonical(doc.model_dump(mode="json"))
    revision = digest(payload.encode())
    with db:
        db.execute("BEGIN IMMEDIATE")
        selection(db, settings, asset)
        if not db.execute(
            """UPDATE audio_work SET state='ready',job=?,updated=?,error=NULL
            WHERE asset=? AND manifest_revision=?""",
            (row["job"], now(), asset, doc.audio.manifest_revision),
        ).rowcount:
            raise ValueError("superseded audio")
        db.execute(
            "INSERT OR IGNORE INTO asr_revisions VALUES(?,?,?,?,?)",
            (asset, revision, doc.audio.manifest_revision, row["job"], payload),
        )
        db.execute("INSERT OR REPLACE INTO canonical_heads VALUES(?,?)", (asset, revision))
    return revision


def run_one(db, settings, asset, budget, confirmed, transport=None):
    if settings.environment == "fixtures" and transport is None:
        raise ValueError("fixtures are offline")
    source, m = prepared(db, settings, asset)
    req = plan(source, settings.primary_asr)
    start = time.monotonic()

    def mark_processing(info):
        with db:
            db.execute("BEGIN IMMEDIATE")
            meeting = selection(db, settings, asset)
            changed = db.execute(
                """UPDATE audio_work SET job=?,state='processing',updated=?,error=NULL
              WHERE asset=? AND item=? AND manifest_revision=? AND state!='ready'""",
                (info["job"], now(), asset, meeting["item"], fingerprint(m)),
            )
            if not changed.rowcount:
                raise ValueError("already ready or superseded audio")

    with closing(trials.connect_trials(settings.root / "asr")) as ledger:
        prior = trials.lookup(ledger, req["job"])
    if prior and prior["state"] == "complete":
        return {"revision": promote(db, settings, asset), "reused": True}
    result = trials.execute(
        settings.root / "asr",
        [source],
        [settings.primary_asr],
        execute=True,
        confirmed=confirmed,
        budget=budget,
        transport=transport,
        before_trial=mark_processing,
    )[0]
    with db:
        db.execute(
            """UPDATE audio_work SET job=?,state=?,attempts=attempts+1,updated=?,error=?
            WHERE asset=? AND manifest_revision=? AND state!='ready'""",
            (req["job"], result["state"], now(), result.get("detail"), asset, fingerprint(m)),
        )
    if result["state"] != "complete":
        raise ValueError("job " + result["state"] + "; reconcile provider ledger before proceeding")
    return {"revision": promote(db, settings, asset), "seconds": round(time.monotonic() - start, 3)}
