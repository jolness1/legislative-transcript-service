"""Local, revisioned caption ingestion. No public output or media playback."""

import asyncio
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import httpx

from .captions import Segment, english_track, parse_vtt, playlist, render, unwrap
from .client import retry_delay
from .models import Transcript
from .montana import EXCLUDED, uuid
from .store import canonical, digest

VERSION = "1"
HOST = "streaming-content.legmt.gov"


class Missing(Exception):
    pass


def checked(url):
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.netloc != HOST
        or not parts.path.startswith(("/pmc/", "/mc/"))
        or ".." in unquote(parts.path)
        or "\\" in unquote(parts.path)
    ):
        raise Missing("untrusted media URL")
    return parts.path


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix("." + uuid4().hex + ".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)


class Download:
    def __init__(self, http):
        self.http = http
        self.requests = self.size = 0
        self.next_at = 0.0
        self.lock = asyncio.Lock()
        self.blocked = False
        self.total_limit = 256 * 1024**2

    async def __call__(self, url):
        checked(url)
        for attempt in range(3):
            async with self.lock:
                await asyncio.sleep(max(0, self.next_at - time.monotonic()))
                if self.blocked:
                    raise Missing("access paused")
                self.next_at = time.monotonic() + 0.125
            self.requests += 1
            try:
                async with asyncio.timeout(40):
                    async with self.http.stream("GET", url, follow_redirects=False) as response:
                        status = response.status_code
                        if status == 200:
                            raw = bytearray()
                            async for chunk in response.aiter_bytes():
                                self.size += len(chunk)
                                if self.size > self.total_limit:
                                    self.blocked = True
                                    raise Missing("transfer limit")
                                raw.extend(chunk)
                                if len(raw) > 16 * 1024**2:
                                    raise Missing("oversized")
                            return bytes(raw)
                        if status in (401, 403, 429):
                            self.blocked = True
                            delay = retry_delay(response.headers.get("retry-after", ""))
                            raise Missing(f"HTTP {status}, retry after {delay}s")
                        if status < 500:
                            raise Missing(f"HTTP {status}")
            except (httpx.HTTPError, TimeoutError):
                pass
            if attempt < 2:
                await asyncio.sleep(2**attempt)
        raise Missing("upstream failure")


def fingerprint(obj):
    return digest(canonical(obj).encode())


def normalize(asset, segments, results, finite, standalone, revision_input):
    origins: dict[int, int] = {}
    unique = {}
    files = []
    gaps = []
    downloaded = parsed = 0
    uncertain = False
    for seg, (raw, error) in zip(segments, results, strict=True):
        info = {
            "sequence": seg.sequence if not standalone else None,
            "epoch": seg.epoch,
            "start_ms": seg.start,
            "end_ms": seg.end,
            "pdt": seg.pdt,
            "path_hash": digest(checked(seg.url).encode()),
        }
        files.append(info)
        if raw is not None:
            downloaded += 1
            info["sha256"] = digest(raw)
            try:
                mapping, lines, errors = parse_vtt(raw)
                if errors:
                    info["bad_cues"] = errors
                    error = "malformed cues"
            except ValueError:
                error = "invalid WebVTT"
                lines = []
                mapping = None
        if error:
            info["error"] = error
            gaps.append({"start_ms": seg.start, "end_ms": seg.end or None})
        else:
            parsed += 1
        if raw is None:
            continue
        offset = seg.start * 90
        if mapping and not standalone:
            pts, local = mapping
            origin = origins.setdefault(seg.epoch, pts - offset)
            unwrapped = unwrap(pts, origin + offset)
            if abs(unwrapped - origin - offset) > 90000:
                uncertain = True
                info["clock_conflict"] = True
            offset = unwrapped - origin - local * 90
            info.update(mpegts=pts, local_ms=local, unwrapped_pts=unwrapped)
        elif not standalone:
            uncertain = True
        for line in lines:
            start = line.start + (offset + 45) // 90
            end = start + line.end - line.start
            if start < 0:
                uncertain = True
                info.setdefault("negative_offsets", []).append(line.index)
                continue
            key = (seg.epoch, start, end, line.text)
            ref = {
                "blob_sha256": info["sha256"],
                "segment_sequence": info["sequence"],
                "cue_index": line.index,
                "identifier": line.identifier,
                "settings": line.settings,
                "local_start_ms": line.start,
                "local_end_ms": line.end,
            }
            if key not in unique:
                unique[key] = {
                    "cue_id": "c-" + fingerprint([asset, *key])[:24],
                    "start_ms": start,
                    "end_ms": end,
                    "text": line.text,
                    "speaker": None,
                    "source_refs": [],
                }
            unique[key]["source_refs"].append(ref)
    cues = sorted(unique.values(), key=lambda c: c["start_ms"])
    failed = len(files) - parsed
    status = "complete" if finite and not failed else "partial" if parsed else "failed"
    revision = fingerprint([VERSION, asset, revision_input, finite, files])
    coverage = {
        "expected_segments": len(files) if finite else None,
        "downloaded_segments": downloaded,
        "parsed_segments": parsed,
        "failed_segments": failed,
        "caption_status": status,
        "gaps": gaps,
        "note": "Completeness measures source files, not speech accuracy.",
    }
    timeline = "uncertain" if uncertain or len(origins) > 1 or failed or not finite else "estimated"
    transcript = Transcript.model_validate(
        {
            "recording_key": "mtleg:asset:" + asset,
            "revision": revision,
            "source_kind": "official_captions",
            "language": "en",
            "duration_ms": segments[-1].end or None,
            "timeline_status": timeline,
            "coverage": coverage,
            "cues": cues,
            "created_at": datetime.now(UTC),
            "provenance": {
                "adapter": "montana_legislature",
                "parser_version": VERSION,
                "input_hash": revision_input,
            },
        }
    )
    return transcript, files


async def ingest(item, fetch, root: Path):
    video = item.get("video") or {}
    asset = uuid(video.get("assetId"))
    if not asset or video.get("liveOutputStatus") == 1 or EXCLUDED.search(item.get("title") or ""):
        raise Missing("ineligible recording")
    folder = root / "recordings" / asset
    direct = next(
        (
            s["fullUrl"]
            for s in item.get("subtitles") or []
            if s.get("fullUrl") and (s.get("language") or "").lower().split("-")[0] == "en"
        ),
        None,
    )
    raw = None
    if direct:
        try:
            checked(direct)
            raw = await fetch(direct)
            if parse_vtt(raw)[2] and video.get("fullHlsUrl"):
                raise ValueError("malformed standalone cues")
        except (Missing, ValueError):
            if not video.get("fullHlsUrl"):
                raise
            raw = None
    if raw is not None:
        assert direct is not None
        finite = True
        segments = [Segment(0, 0, direct, 0, int((item.get("duration") or 0) * 1000), None)]
        results = [(raw, None)]
        revision_input = digest(raw)
    else:
        master = video.get("fullHlsUrl")
        if not master:
            raise Missing("archive pending")
        checked(master)
        master_data = await fetch(master)
        url = english_track(master_data, master)
        checked(url)
        manifest = await fetch(url)
        segments, finite = playlist(manifest, url)
        revision_input = fingerprint(
            [(s.sequence, s.epoch, checked(s.url), s.start, s.end, s.pdt, s.gap) for s in segments]
        )
        cache = folder / "cache" / revision_input
        # Keep a private copy with signed queries removed.
        for data in (master_data, manifest):
            clean = sanitize_manifest(data)
            write(root / "blobs" / digest(clean), clean)
        limit = asyncio.Semaphore(4)

        async def get(seg):
            if seg.gap:
                return None, "declared gap"
            key = cache / str(seg.sequence)
            async with limit:
                if key.exists():
                    sha = key.read_text()
                    blob = root / "blobs" / sha
                    if (
                        re.fullmatch("[a-f0-9]{64}", sha)
                        and blob.is_file()
                        and digest(content := blob.read_bytes()) == sha
                    ):
                        return content, None
                try:
                    content = await fetch(seg.url)
                except Missing as exc:
                    return None, str(exc)
                sha = digest(content)
                write(root / "blobs" / sha, content)
                try:
                    if not parse_vtt(content)[2] and finite:
                        write(key, sha.encode())
                except ValueError:
                    pass
                return content, None

        # Bound scheduled tasks as well as concurrent network requests.
        results = []
        for first in range(0, len(segments), 32):
            results.extend(await asyncio.gather(*(get(s) for s in segments[first : first + 32])))
        if finite:
            try:
                latest = await fetch(url)
                finite = sanitize_manifest(latest) == sanitize_manifest(manifest)
            except Missing:
                finite = False
    if raw is not None:
        write(root / "blobs" / digest(raw), raw)
    transcript, files = normalize(asset, segments, results, finite, raw is not None, revision_input)
    if raw is None:
        source = {
            "master": digest(sanitize_manifest(master_data)),
            "subtitle_playlist": digest(sanitize_manifest(manifest)),
        }
        write(folder / "sources" / (revision_input + ".json"), canonical(source).encode())
    dest = folder / "revisions" / transcript.revision
    if (dest / "transcript.json").exists():
        return Transcript.model_validate_json((dest / "transcript.json").read_bytes())
    write(dest / "files.json", canonical(files).encode())
    write(dest / "transcript.vtt", render(transcript.cues).encode())
    write(dest / "transcript.json", transcript.model_dump_json().encode())
    return transcript


def sanitize_manifest(data):
    return re.sub(rb'\?[^"\s]*', b"", data)
