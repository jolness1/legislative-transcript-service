"""Optional archive timing checks. Video samples stay in memory."""

import json
import subprocess
from contextlib import closing
from urllib.parse import urljoin

from .captions import lines_of, playlist, unwrap
from .ingest import checked, write
from .store import connect, digest
from .verify import revision_dir, verify


def first_video_pts(raw):
    command = [
        "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "pipe",
        "-f",
        "mpegts",
        "-select_streams",
        "v:0",
        "-show_entries",
        "packet=pts:stream=time_base",
        "-of",
        "json",
        "pipe:0",
    ]
    proc = subprocess.run(command, input=raw, capture_output=True, timeout=20, check=True)
    data = json.loads(proc.stdout)
    if data["streams"][0]["time_base"] != "1/90000":
        raise ValueError("unexpected video clock")
    return int(data["packets"][0]["pts"])


def video_track(raw, url):
    lines = lines_of(raw)
    for index, line in enumerate(lines[:-1]):
        if line.startswith("#EXT-X-STREAM-INF:") and not lines[index + 1].startswith("#"):
            return urljoin(url, lines[index + 1])
    raise ValueError("video playlist unavailable")


def checkpoints(transcript):
    # Select substantive cues nearest the start, midpoint and end for listening.
    cues = [c for c in transcript.cues if len(c.text.strip()) >= 20]
    if not cues or not transcript.duration_ms:
        raise ValueError("no sample cues")
    return [
        min(cues, key=lambda c: abs(c.start_ms - pos))
        for pos in (0, transcript.duration_ms // 2, transcript.duration_ms)
    ]


async def probe(root, asset, revision, fetch):
    transcript = verify(root, asset, revision)
    if transcript.coverage.caption_status != "complete":
        raise ValueError("incomplete caption revision")
    folder = revision_dir(root, asset, revision)
    files = json.loads((folder / "files.json").read_bytes())
    with closing(connect(root)) as db:
        row = db.execute(
            """SELECT o.hash,o.target FROM source_observations o
          JOIN stream_items i ON i.id=o.target WHERE i.asset=? AND o.state='archive_listed'
          ORDER BY o.observed DESC LIMIT 1""",
            (asset,),
        ).fetchone()
    if not row:
        raise ValueError("missing local discovery data")
    item = json.loads((root / "blobs" / row["hash"]).read_bytes())
    if item["video"]["assetId"] != asset:
        raise ValueError("recording has changed")
    master = item["video"]["fullHlsUrl"]
    checked(master)
    url = video_track(await fetch(master), master)
    checked(url)
    data = await fetch(url)
    videos, finite = playlist(data, url)
    if (
        not finite
        or len(files) != len(videos)
        or any(
            (s.sequence, s.epoch, s.start) != (f["sequence"], f["epoch"], f["start_ms"])
            for s, f in zip(videos, files, strict=True)
        )
    ):
        raise ValueError("video and subtitle playlists need manual matching")
    samples = []
    points = checkpoints(transcript)
    sequences = {c.source_refs[0].segment_sequence: c for c in points}
    for segment, info in zip(videos, files, strict=True):
        if segment.sequence not in sequences and segment != videos[0]:
            continue
        checked(segment.url)
        sample = await fetch(segment.url)
        pts = first_video_pts(sample)
        clock = info["mpegts"]
        cue = sequences.get(segment.sequence)
        samples.append(
            {
                "sequence": segment.sequence,
                "video_pts": pts,
                "caption_pts": clock,
                "delta_ticks": unwrap(pts, clock) - clock,
                "video_pdt": segment.pdt,
                "caption_pdt": info["pdt"],
                "video_sha256": digest(sample),
                "cue_id": cue.cue_id if cue else None,
                "cue_start_ms": cue.start_ms if cue else None,
                "cue_text": cue.text if cue else None,
            }
        )
    report = {
        "revision": revision,
        "player": "https://streaming-video.legmt.gov/browse/item/" + row["target"],
        "video_playlist_hash": digest(data),
        "samples": samples,
    }
    write(folder / "timing.json", json.dumps(report, indent=2).encode())
    return samples
