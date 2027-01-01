"""Fixed benchmark intervals in recording time. Only verified local inputs."""

import json
import tempfile
from pathlib import Path

from .asr import Input
from .audio import command, sha, source, validate
from .ingest import Missing, write
from .store import canonical
from .targets import TARGETS

# Seconds. Include context before the exact starts reviewed in the CC worksheet.
SHORT = {
    "judiciary": [
        (125, "opening"),
        (1010, "public testimony"),
        (3050, "speaker changes"),
        (5760, "midpoint"),
        (8610, "testimony"),
        (10980, "questions"),
        (12033, "closing"),
    ],
    "senate": [(714, "SB 63 omissions"), (1158, "SB 208 omissions"), (1794, "SB 236 omissions")],
    "house": [(443, "HB 236 identifiers"), (2495, "HB 345 committee roles")],
    "agriculture": [(1316, "SB 79 after recess"), (1654, "SB 80 documentation")],
    "government": [(590, "quiet opening"), (10065, "recess music")],
    "resources": [(827, "rapid introductions"), (13700, "waiting screen")],
}


def intervals(name, mode, duration):
    if mode == "short":
        return [(s * 1000, (s + 90) * 1000, title) for s, title in SHORT[name]]
    if mode == "hearing" and name == "judiciary":
        return [(125000, 12123000, "HB 121 crowded hearing")]
    if mode == "whole":
        return [(0, duration, "whole archive")]
    raise ValueError("use short, whole or judiciary hearing")


def samples(targets, mode, prepare=False):
    result = []
    for name in targets:
        meta, path = source(name)
        folder = path.parent
        duration = meta["duration_ms"]
        selected = []
        for start, end, reason in intervals(name, mode, duration):
            if not 0 <= start < end <= duration:
                raise Missing("sample outside verified audio")
            dest = folder / "samples" / meta["audio_hash"] / f"{start}-{end}.json"
            if mode == "whole":
                sample = path
            elif dest.exists():
                h = json.loads(dest.read_bytes())["hash"]
                if len(h) != 64 or not h.isalnum():
                    raise Missing("invalid clip hash")
                sample = folder / (h + ".flac")
                if sha(sample) != h:
                    raise Missing("damaged clip")
            elif prepare:
                with tempfile.TemporaryDirectory(dir=folder) as tmp:
                    clip = Path(tmp) / "sample.flac"
                    command(
                        [
                            "ffmpeg",
                            "-nostdin",
                            "-v",
                            "error",
                            "-xerror",
                            "-protocol_whitelist",
                            "file",
                            "-ss",
                            str(start / 1000),
                            "-i",
                            str(path),
                            "-t",
                            str((end - start) / 1000),
                            "-map",
                            "0:a:0",
                            "-c:a",
                            "flac",
                            str(clip),
                        ]
                    )
                    config, length = validate(clip, end - start)
                    if (
                        config["channels"] != meta["config"]["channels"]
                        or abs(length - (end - start)) > 2
                    ):
                        raise Missing("inaccurate clip")
                    sample = folder / (sha(clip) + ".flac")
                    clip.replace(sample)
                    write(dest, canonical({"hash": sample.stem}).encode())
            else:
                raise Missing("run benchmark prepare first")
            audio = Input(
                TARGETS[name].asset,
                meta["audio_hash"],
                sample,
                sample.stem,
                start,
                end - start,
                meta["config"]["channels"],
            )
            selected.append(audio.identity | {"reason": reason})
            result.append(audio)
        if prepare:
            write(
                folder / "selections" / (mode + ".json"),
                canonical({"target": meta["target"], "mode": mode, "samples": selected}).encode(),
            )
    return result
