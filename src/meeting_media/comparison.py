"""Private window selection, blinded listening review and local result loading."""

import json
import os
import random
from pathlib import Path

from .asr import plan
from .audio import sha, source
from .captions import parse_vtt, stamp
from .ingest import Missing, fingerprint, write
from .samples import SHORT
from .store import canonical
from .targets import TARGETS, inventory
from .trials import connect_trials, lookup

FIELDS = ("bill", "money", "vote", "negation", "name", "affiliation")


def windows(name, audio, mode, seed):
    lo = audio.start_ms
    hi = lo + audio.duration_ms
    if mode == "short":
        return [(lo, hi, "challenge", dict(SHORT[name])[lo // 1000])]
    fixed = [
        (s * 1000, s * 1000 + 90000, "challenge", reason)
        for s, reason in SHORT[name]
        if lo <= s * 1000 and s * 1000 + 90000 <= hi
    ]
    rng = random.Random(f"{seed}:{audio.audio_hash}")
    for _ in range(1000):
        if sum(w[2] == "held_out" for w in fixed) >= 5:
            break
        a = rng.randrange(lo, hi - 60000)
        if all(a >= end or a + 60000 <= start for start, end, *_ in fixed):
            fixed.append((a, a + 60000, "held_out", "random sample"))
    return sorted(fixed)


def baseline(target):
    path = target.folder / "baseline.vtt"
    if path.exists():
        _, lines, errors = parse_vtt(path.read_bytes())
        if not errors:
            return [{"text": c.text, "start_ms": c.start, "end_ms": c.end} for c in lines]
    for root in ("development", "fixtures"):
        for file in Path(".state", root, "recordings", target.asset).glob(
            "revisions/*/transcript.json"
        ):
            t = json.loads(file.read_bytes())
            if (
                t["coverage"]["caption_status"] == "complete"
                and t["source_kind"] == "official_captions"
            ):
                return [{k: c[k] for k in ("text", "start_ms", "end_ms")} for c in t["cues"]]
    return None


def dataset(root, inputs, mode, providers, seed):
    """Build comparison only from the requested content hashes, never from a glob of runs."""
    db = connect_trials(root)
    names = {t.asset: n for n, t in TARGETS.items()}
    manifest = {}
    cases = []
    runs = {}
    cc = {}
    try:
        for audio in inputs:
            name = names[audio.asset]
            target = TARGETS[name]
            if name not in manifest:
                meta, _ = source(name)
                manifest[name] = inventory(name) | {
                    "acquisition": {
                        k: v for k, v in meta.items() if k not in ("segments", "target")
                    },
                    "segment_count": len(meta["segments"]),
                    "segment_hashes": [s["hash"] for s in meta["segments"]],
                }
                cc[name] = baseline(target)
            result = {}
            for p in providers:
                info = plan(audio, p)
                job = info["job"]
                saved = lookup(db, job)
                row = dict(saved) if saved else {"state": "not_started"}
                row["request"] = info
                runs[job] = row
                if row["state"] == "complete":
                    folder = root / "runs" / job
                    if sha(folder / (row["raw_hash"] + ".json")) != row["raw_hash"]:
                        raise Missing("provider evidence checksum mismatch")
                    r = json.loads((folder / "normalized.json").read_bytes())
                    if r["request"] != info or r["raw_hash"] != row["raw_hash"]:
                        raise Missing("provider revision mismatch")
                    result[p] = r
                    row["labels"] = len({w["cluster"] for w in r["units"] if w["cluster"]})
                    row["timing"] = r["timing"]
            for start, end, category, reason in windows(name, audio, mode, seed):
                case = {
                    "name": name,
                    "audio": audio.identity,
                    "start_ms": start,
                    "end_ms": end,
                    "category": category,
                    "reason": reason,
                    "mode": mode,
                }
                case["id"] = fingerprint(case)

                def subset(words, start=start, end=end):
                    return [w for w in words if start <= w["start_ms"] < end]

                candidates = {p: subset(r["units"]) for p, r in result.items()}
                if cc[name] is not None:
                    candidates["CC"] = subset(cc[name])
                case["candidates"] = candidates
                case["audio_path"] = audio.path
                case["jobs"] = {p: r["request"]["job"] for p, r in result.items()}
                cases.append(case)
    finally:
        db.close()
    return {"manifest": manifest, "cases": cases, "runs": runs, "seed": seed, "mode": mode}


def comparison_dir(root, data):
    key = fingerprint([[c["id"] for c in data["cases"]], sorted(data["runs"])])
    return root / "comparisons" / key


def review(root, data):
    dest = comparison_dir(root, data)
    private = []
    cards = []
    for case in data["cases"]:
        start, end = case["start_ms"], case["end_ms"]
        rows = {}
        mapping = {}
        labels = sorted(n for n in case["candidates"] if n != "CC")
        random.Random(case["id"]).shuffle(labels)
        for i, name in enumerate(labels + (["CC"] if "CC" in case["candidates"] else [])):
            key = "CC" if name == "CC" else chr(65 + i)
            mapping[key] = name
            units = case["candidates"][name]
            turns: list[dict] = []
            for w in units:
                who = (w.get("cluster") or "?").rsplit(":", 1)[-1]
                if (
                    not turns
                    or turns[-1]["speaker"] != who
                    or w["start_ms"] - turns[-1]["end_ms"] > 1500
                ):
                    turns.append(
                        {
                            "start_ms": w["start_ms"],
                            "end_ms": w["end_ms"],
                            "speaker": who,
                            "text": "",
                        }
                    )
                turns[-1]["end_ms"] = min(w["end_ms"], end)
                turns[-1]["text"] = (turns[-1]["text"] + " " + w["text"]).strip()
            rows[key] = turns
        binding = fingerprint([case["id"], case["jobs"], case["candidates"], mapping])
        card = {k: case[k] for k in ("id", "start_ms", "end_ms", "category", "reason", "name")}
        card.update(
            binding=binding,
            source=TARGETS[case["name"]].player
            + "?videoPlayback=true&timeCode="
            + stamp(start)[:8],
            audio=os.path.relpath(case["audio_path"], dest),
            origin=case["audio"]["start_ms"],
            candidates=rows,
        )
        cards.append(card)
        private.append(
            {"id": case["id"], "binding": binding, "providers": mapping, "jobs": case["jobs"]}
        )
    template = Path(__file__).with_name("benchmark.html").read_text()
    payload = json.dumps({"cards": cards, "fields": FIELDS}).replace("<", "\\u003c")
    write(dest / "review.html", template.replace("__PAYLOAD__", payload).encode())
    write(dest / "mapping.json", canonical(private).encode())
    write(
        dest / "selection.json",
        canonical(
            {
                **data["manifest"],
                "windows": [
                    {k: v for k, v in c.items() if k not in ("audio_path", "candidates")}
                    for c in data["cases"]
                ],
            }
        ).encode(),
    )
    return dest / "review.html"
