"""Offline listening excerpts and word-level corrections for completed trials."""

import base64
import json
import wave
from difflib import SequenceMatcher
from io import BytesIO
from itertools import combinations, pairwise
from pathlib import Path

from .audio import command
from .captions import stamp
from .comparison import review
from .ingest import Missing, fingerprint, write
from .metrics import tokens
from .targets import TARGETS

LENGTH = 30_000
KINDS = ("Incorrect", "Missing", "Added", "Name", "Speaker")


def excerpt(case, start):
    end = start + LENGTH
    candidates = {
        p: [w for w in words if start <= w["start_ms"] < end]
        for p, words in case["candidates"].items()
        if p != "CC"
    }
    item = {
        **case,
        "candidates": candidates,
        "start_ms": start,
        "end_ms": end,
        "id": fingerprint(["highlights-v1", case["id"], start, end]),
    }
    return item


def contrast(case):
    """Prefer disagreements and changes of speaker. This is not an accuracy score."""
    texts = []
    changes = 0
    for words in case["candidates"].values():
        texts.append(tokens(" ".join(w["text"] for w in words)))
        changes += sum(a["cluster"] != b["cluster"] for a, b in pairwise(words))
    return (
        sum(
            1 - SequenceMatcher(None, a, b, autojunk=False).ratio()
            for a, b in combinations(texts, 2)
        )
        + min(changes, 12) * 0.035
    )


def shortlist(data):
    if any(r["state"] != "complete" for r in data["runs"].values()):
        raise Missing("all selected providers must have completed the requested recording")
    targeted = []
    random_samples = []
    for case in data["cases"]:
        start = case["start_ms"]
        if case["category"] == "held_out":
            # Do not select representative windows based on provider performance.
            random_samples.append(excerpt(case, start))
        else:
            options = [excerpt(case, s) for s in range(start, case["end_ms"] - LENGTH + 1, 5000)]
            targeted.append(max(options, key=contrast))
    targeted.sort(key=contrast, reverse=True)
    primary = targeted[:4] + random_samples[:2]
    more = targeted[4:] + random_samples[2:]
    return {
        **data,
        "cases": sorted(primary, key=lambda c: c["start_ms"])
        + sorted(more, key=lambda c: c["start_ms"]),
    }


def sound(case):
    offset = case["start_ms"] - case["audio"]["start_ms"]
    raw = command(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-protocol_whitelist",
            "file",
            "-ss",
            str(offset / 1000),
            "-i",
            str(case["audio_path"]),
            "-t",
            str(LENGTH / 1000),
            "-map",
            "0:a:0",
            "-ar",
            "24000",
            "-ac",
            "1",
            "-f",
            "s16le",
            "pipe:1",
        ]
    )
    if abs(len(raw) - LENGTH * 48) > 64:
        raise Missing("incomplete listening excerpt")
    output = BytesIO()
    with wave.open(output, "wb") as stream:
        stream.setparams((1, 2, 24000, 0, "NONE", "NONE"))
        stream.writeframes(raw)
    return "data:audio/wav;base64," + base64.b64encode(output.getvalue()).decode()


def page(root, data):
    folder = review(root, data).parent
    mapping = json.loads((folder / "mapping.json").read_bytes())
    cards = []
    for case, m in zip(data["cases"], mapping, strict=True):
        start = case["start_ms"]
        card = {k: case[k] for k in ("id", "start_ms", "end_ms", "category", "reason", "name")}
        card.update(
            binding=m["binding"],
            audio=sound(case),
            url=TARGETS[case["name"]].player + "?videoPlayback=true&timeCode=" + stamp(start)[:8],
        )
        card["candidates"] = {}
        for key, p in m["providers"].items():
            labels: dict = {}
            card["candidates"][key] = [
                [
                    w["start_ms"],
                    min(w["end_ms"], case["end_ms"]),
                    labels.setdefault(w["cluster"], len(labels) + 1) if w["cluster"] else "?",
                    w["text"],
                ]
                for w in case["candidates"][p]
            ]
        cards.append(card)
    template = Path(__file__).with_name("highlights.html").read_text()
    blob = json.dumps({"cards": cards, "kinds": KINDS}).replace("<", "\\u003c")
    path = folder / "highlights.html"
    write(path, template.replace("__PAYLOAD__", blob).encode())
    return path


def resolve_flags(case, mapping, flags):
    """Derive the original quote, provider and timestamps from bound evidence only."""
    if not isinstance(flags, list):
        raise TypeError("expected a list of flags")
    result = []
    for f in flags:
        p = mapping["providers"][f["candidate"]]
        kind = f["kind"]
        words = case["candidates"][p]
        correction = f.get("correction", "")
        if kind not in KINDS or not isinstance(correction, str):
            raise ValueError("invalid correction")
        if kind == "Missing":
            start = end = f["at"]
            if type(start) is not int or not case["start_ms"] <= start <= case["end_ms"]:
                raise ValueError("omission outside clip")
            text = ""
        else:
            i, j = f["first"], f["last"]
            if type(i) is not int or type(j) is not int or not 0 <= i <= j < len(words):
                raise ValueError("invalid selected words")
            start = words[i]["start_ms"]
            end = min(case["end_ms"], max(w["end_ms"] for w in words[i : j + 1]))
            text = " ".join(w["text"] for w in words[i : j + 1])
        result.append(
            {
                "provider": p,
                "job": case["jobs"][p],
                "kind": kind,
                "start_ms": start,
                "end_ms": end,
                "text": text,
                "correction": correction,
            }
        )
    return result
