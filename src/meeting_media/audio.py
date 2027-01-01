"""Finite archive audio acquisition. FFmpeg only sees local media bytes."""

import asyncio
import fcntl
import hashlib
import json
import re
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urljoin

import httpx

from .captions import lines_of, playlist
from .ingest import Download, Missing, checked, fingerprint, sanitize_manifest, write
from .store import canonical, digest
from .targets import ROOT, TARGETS, inventory, resolve


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def command(args, data=None):
    result = subprocess.run(args, input=data, capture_output=True, timeout=900, check=False)
    if result.returncode or result.stderr:
        raise Missing("local media verification failed")
    return result.stdout


def probe(source, packets=False):
    pipe = isinstance(source, bytes)
    fields = "stream=codec_type,codec_name,channels,sample_rate,start_time,duration"
    if packets:
        fields += ":packet=pts_time,duration_time"
    args = ["ffprobe", "-v", "error", "-protocol_whitelist", "pipe" if pipe else "file"]
    if packets:
        args += ["-select_streams", "a:0"]
    result = json.loads(
        command(
            [*args, "-show_entries", fields, "-of", "json", "pipe:0" if pipe else str(source)],
            source if pipe else None,
        )
    )
    streams = result["streams"]
    track = next((s for s in streams if s["codec_type"] == "audio"), None)
    if not track or not track.get("channels") or not int(track.get("sample_rate", 0)):
        raise Missing("no usable audio")
    config = {k: track[k] for k in ("codec_name", "channels", "sample_rate")}
    if not packets:
        if len(streams) != 1:
            raise Missing("expected audio only")
        return config, round(float(track["duration"]) * 1000)
    packets = result.get("packets", [])
    if not packets:
        raise Missing("no audio packets")
    start = float(packets[0]["pts_time"])
    end = start
    for packet in packets:
        ts = float(packet["pts_time"])
        if abs(ts - end) > 0.06:
            raise Missing("audio clock jump")
        end = ts + float(packet.get("duration_time", 0))
    return config, round(start * 1000), round((end - start) * 1000)


def validate(path, expected):
    config, duration = probe(path)
    if abs(duration - expected) > max(120, min(1000, expected * 0.001)):
        raise Missing("duration mismatch")
    command(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-protocol_whitelist",
            "file",
            "-i",
            str(path),
            "-f",
            "null",
            "-",
        ]
    )
    return config, duration


def attrs(line):
    return {k: v.strip('"') for k, v in re.findall(r'([A-Z-]+)=("[^"]*"|[^,]+)', line)}


def choices(raw, url):
    lines = lines_of(raw)
    if any(l.startswith("#EXTINF:") for l in lines):
        return [("direct", url)]
    media = [attrs(l) for l in lines if l.startswith("#EXT-X-MEDIA:")]
    variants = []
    for i, line in enumerate(lines[:-1]):
        if line.startswith("#EXT-X-STREAM-INF:") and not lines[i + 1].startswith("#"):
            a = attrs(line)
            variants.append((int(a["BANDWIDTH"]), lines[i + 1], a))
    options = []
    for bandwidth, uri, a in variants:
        for m in media:
            if (
                m.get("TYPE") == "AUDIO"
                and m.get("URI")
                and m.get("GROUP-ID") == a.get("AUDIO")
                and a.get("AUDIO")
            ):
                eng = m.get("LANGUAGE", "").lower().split("-")[0] in ("eng", "en")
                if eng or m.get("DEFAULT") == "YES":
                    options.append((0 if eng else 1, bandwidth, "external", m["URI"]))
        audio = "RESOLUTION" not in a and re.fullmatch(
            r"(mp4a|opus|ac-3|ec-3|flac)[^,]*", a.get("CODECS", ""), re.IGNORECASE
        )
        options.append((2 if audio else 3, bandwidth, "audio_variant" if audio else "muxed", uri))
    return list(dict.fromkeys((k, urljoin(url, u)) for _, _, k, u in sorted(options)))


def parse_media(raw, url):
    lines = lines_of(raw)
    maps = [l for l in lines if l.startswith("#EXT-X-MAP:")]
    if len(maps) > 1 or (
        maps
        and (
            "BYTERANGE" in maps[0]
            or any(l.startswith("#EXTINF") for l in lines[: lines.index(maps[0])])
        )
    ):
        raise Missing("unsupported initialization map")
    init = urljoin(url, attrs(maps[0])["URI"]) if maps else None
    cleaned = "\n".join(["#EXTM3U", *(l for l in lines if l not in maps)]).encode()
    segments, finite = playlist(cleaned, url)
    if not finite or any(
        s.gap or s.epoch != segments[0].epoch or s.sequence != segments[0].sequence + i
        for i, s in enumerate(segments)
    ):
        raise Missing("nonfinite, gap or discontinuity")
    for s in segments:
        checked(s.url)
    if init:
        checked(init)
    return init, segments


def extract(raw, init, seg):
    config, start, length = probe(init + raw, True)
    if length <= 0 or abs(seg.end - seg.start - length) > 200:
        raise Missing("segment duration mismatch")
    if init:
        # Only a single external audio track is supported for fragmented MP4.
        if b"moof" not in raw or b"mdat" not in raw or b"vide" in init or init.count(b"soun") != 1:
            raise Missing("unsupported fragmented MP4")
        content = raw
    else:
        if raw[:1] != b"G" or len(raw) % 188:
            raise Missing("unsupported transport stream")
        content = command(
            [
                "ffmpeg",
                "-v",
                "error",
                "-xerror",
                "-protocol_whitelist",
                "pipe",
                "-f",
                "mpegts",
                "-i",
                "pipe:0",
                "-map",
                "0:a:0",
                "-c:a",
                "copy",
                "-f",
                "adts" if config["codec_name"] == "aac" else "mpegts",
                "pipe:1",
            ],
            raw,
        )
    return content, {
        "config": config,
        "pts_ms": start,
        "duration_ms": length,
        "bytes": len(raw),
        "source_hash": digest(raw),
        "hash": digest(content),
    }


class Network(Download):
    async def request(self, url, body):
        # Only fixed agency API routes from resolve() use this method.
        async with self.lock:
            await asyncio.sleep(max(0, self.next_at - time.monotonic()))
            self.next_at = time.monotonic() + 0.125
        async with self.http.stream(
            "POST" if body else "GET", url, json=body, follow_redirects=False
        ) as response:
            if response.status_code != 200:
                raise Missing(f"metadata HTTP {response.status_code}")
            data = bytearray()
            async for part in response.aiter_bytes():
                data.extend(part)
                if len(data) > 16 * 1024**2:
                    raise Missing("oversize metadata")
            return bytes(data)


async def collect(t, master, fetch, progress, *, fresh=False):
    master_data = await fetch(master)
    for kind, url in choices(master_data, master):
        try:
            data = master_data if master == url else await fetch(url)
            init_url, segments = parse_media(data, url)
            init = await fetch(init_url) if init_url else b""
            first = await fetch(segments[0].url)
            sample = await asyncio.to_thread(extract, first, init, segments[0])
            break
        except Missing as exc:
            if "HTTP" in str(exc) or "limit" in str(exc):
                raise
    else:
        raise Missing("no supported finite audio rendition")
    # Some interim item records omit duration. Require a finite, bounded VOD
    # and verify its decoded duration against the complete playlist below.
    if t.duration is None and not 0 < segments[-1].end <= 36_000_000:
        raise Missing("unsupported archive length")
    if t.duration is not None and abs(segments[-1].end - t.duration * 1000) > 2000:
        raise Missing("wrong archive duration")
    manifest = {
        "master": digest(sanitize_manifest(master_data)),
        "playlist": digest(sanitize_manifest(data)),
        "init": digest(init),
        "path": digest(checked(url).encode()),
        "first_hash": digest(first),
        "kind": kind,
    }
    cache = t.folder / "cache" / fingerprint(manifest)
    cache.mkdir(parents=True, exist_ok=True)
    entries = []

    async def one(s):
        meta = cache / f"{s.sequence}.json"
        dest = cache / f"{s.sequence}.audio"
        identity = {
            "sequence": s.sequence,
            "epoch": s.epoch,
            "start_ms": s.start,
            "end_ms": s.end,
            "pdt": s.pdt,
            "path_hash": digest(checked(s.url).encode()),
        }
        if not fresh and meta.exists() and dest.exists():
            saved = json.loads(meta.read_bytes())
            if all(saved.get(k) == v for k, v in identity.items()) and sha(dest) == saved["hash"]:
                return saved
        try:
            content, info = (
                sample
                if s == segments[0]
                else await asyncio.to_thread(extract, await fetch(s.url), init, s)
            )
        except (Missing, ValueError, KeyError) as exc:
            raise Missing(
                f"segment {s.sequence} failed: {exc if isinstance(exc, Missing) else 'bad bytes'}"
            ) from None
        write(dest, content)
        write(meta, canonical(identity | info).encode())
        return identity | info

    for i in range(0, len(segments), 4):
        batch = await asyncio.gather(*(one(s) for s in segments[i : i + 4]), return_exceptions=True)
        for result in batch:
            if isinstance(result, BaseException):
                raise result
            entries.append(result)
        if i % 100 == 0:
            progress(f"{len(entries)}/{len(segments)} validated")
    if (
        sanitize_manifest(await fetch(master)) != sanitize_manifest(master_data)
        or sanitize_manifest(await fetch(url)) != sanitize_manifest(data)
        or (init_url and digest(await fetch(init_url)) != digest(init))
    ):
        raise Missing("playlist changed; rerun")
    return manifest, cache, entries, init


def assemble(folder, cache, entries, init):
    first = entries[0]
    for entry in entries:
        if entry["config"] != first["config"]:
            raise Missing("audio configuration changed")
        drift = entry["pts_ms"] - first["pts_ms"] - entry["start_ms"]
        if not init:
            wrap_ms = (1 << 33) / 90
            drift -= round(drift / wrap_ms) * wrap_ms
        if abs(drift) > 200:
            raise Missing("presentation timeline discontinuity")
    aac = first["config"]["codec_name"] == "aac"
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        path = Path(tmp) / ("source.mp4" if init else "source.ts")
        with path.open("wb") as stream:
            stream.write(init)
            for e in entries:
                chunk = (cache / f"{e['sequence']}.audio").read_bytes()
                if digest(chunk) != e["hash"]:
                    raise Missing("corrupted audio cache")
                stream.write(chunk)
        dest = Path(tmp) / ("audio.m4a" if aac else "audio.flac")
        command(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "error",
                "-xerror",
                "-protocol_whitelist",
                "file",
                "-f",
                "mov" if init else "aac" if aac else "mpegts",
                "-i",
                str(path),
                "-map",
                "0:a:0",
                "-c:a",
                "copy" if aac else "flac",
                str(dest),
            ]
        )
        config, duration = validate(dest, entries[-1]["end_ms"])
        if any(config[k] != first["config"][k] for k in ("channels", "sample_rate")):
            raise Missing("output layout changed")
        final = folder / (sha(dest) + dest.suffix)
        dest.replace(final)
        return final, config, duration


async def acquire(name, settings, progress=print, *, fresh=False):
    target = TARGETS[name]
    folder = target.folder
    folder.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with (ROOT / "source.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        async with httpx.AsyncClient(timeout=25, trust_env=False) as http, asyncio.timeout(5400):
            fetch = Network(http)
            fetch.total_limit = 12 * 1024**3
            for attempt in range(2):
                master, cc = await resolve(target, settings, fetch.request)
                try:
                    manifest, cache, entries, init = await collect(
                        target, master, fetch, progress, fresh=fresh
                    )
                    break
                except Missing as exc:
                    if attempt or not any(code in str(exc) for code in ("HTTP 403", "HTTP 401")):
                        write(
                            folder / "failure.json",
                            canonical({"error": str(exc), "bytes": fetch.size}).encode(),
                        )
                        raise
                    fetch.blocked = False
            if cc:
                try:
                    write(folder / "baseline.vtt", await fetch(cc))
                except Missing:
                    pass
            split = time.monotonic()
            final, config, duration = await asyncio.to_thread(
                assemble, folder, cache, entries, init
            )
            result = manifest | {
                "target": inventory(name),
                "segments": entries,
                "audio_hash": final.stem,
                "file": final.name,
                "config": config,
                "duration_ms": duration,
                "timeline": "estimated",
                "coverage": "complete",
                "failed_segments": 0,
                "ready_utc": datetime.now(UTC).isoformat(),
                "bytes": fetch.size,
                "requests": fetch.requests,
                "transfer_seconds": split - started,
                "assembly_seconds": time.monotonic() - split,
                "total_seconds": time.monotonic() - started,
            }
            key = fingerprint(result)
            write(folder / "manifests" / (key + ".json"), canonical(result).encode())
            write(folder / "current.json", canonical({"revision": key}).encode())
            return result


def source(name):
    folder = TARGETS[name].folder
    key = json.loads((folder / "current.json").read_bytes())["revision"]
    if not re.fullmatch("[0-9a-f]{64}", key):
        raise Missing("invalid audio revision")
    data = json.loads((folder / "manifests" / (key + ".json")).read_bytes())
    path = folder / data["file"]
    if (
        fingerprint(data) != key
        or data["target"]["asset"] != TARGETS[name].asset
        or path.parent != folder
        or data["coverage"] != "complete"
        or sha(path) != data["audio_hash"]
    ):
        raise Missing("invalid audio artifact")
    return data, path


def worksheet(name):
    from .captions import stamp

    meta, path = source(name)
    duration = meta["duration_ms"]
    sections = []
    for label, pos in [
        ("Opening", min(125000, duration // 8)),
        ("Middle", duration // 2),
        ("Closing", max(0, duration - 45000)),
    ]:
        tc = stamp(pos)[:8]
        sections.append(f"""<fieldset><legend>{label} · {tc}</legend>
        <a target="_blank" rel="noreferrer" href="{TARGETS[name].player}?videoPlayback=true&amp;timeCode={tc}">Official video</a>
        <button onclick="audio.currentTime={pos / 1000};audio.play()">Play local audio</button>
        <label>Video ms <input type=number min=0 max={duration}></label>
        <label>Audio ms <input type=number min=0 max={duration}></label>
        <output></output></fieldset>""")
    dest = path.parent / "alignment.html"
    page = f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>Audio alignment</title>
    <style>body{{font:17px system-ui;margin:4% auto;max-width:850px}}fieldset{{margin:20px 0}}audio{{width:100%}}</style>
    <h1>Audio alignment · {name}</h1><p>Locate the same distinctive sound in both players.
    Enter elapsed milliseconds from each recording's start. Leave unmatched samples empty.</p>
    <audio id="audio" controls src="{path.name}"></audio><span id="clock"></span>
    {"".join(sections)}<button id="save">Save timing measurements</button>
    <script>const audio=document.querySelector('audio');
    audio.ontimeupdate=()=>document.querySelector('#clock').textContent=Math.round(audio.currentTime*1000)+' ms';
    const read=()=>Array.from(document.querySelectorAll('fieldset'),f=>{{
    const [v,a]=[...f.querySelectorAll('input')].map(x=>x.value===''?null:x.valueAsNumber);
    const diff=v==null||a==null?null:a-v;f.querySelector('output').value=diff==null?'':diff+' ms';
    return {{sample:f.querySelector('legend').textContent,video_ms:v,audio_ms:a,difference_ms:diff}}}});
    document.oninput=read;document.querySelector('#save').onclick=()=>{{
    const a=document.createElement('a');a.download='{name}-alignment.json';
    a.href=URL.createObjectURL(new Blob([JSON.stringify({{hash:'{meta["audio_hash"]}',samples:read()}},null,2)]));a.click()}}</script></html>"""
    write(dest, page.encode())
    return dest
