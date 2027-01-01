"""Frozen attribution inputs, append-only reviewer batches and immutable mappings."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import attribution, references
from .asr import normalize
from .audio import sha
from .canonical import now, selection
from .ingest import fingerprint
from .references import require
from .store import canonical, digest
from .targets import ROOT, TARGETS

HEARING = "244081e9a83d2c8fc8a17e4130ebd5fca544cf86ddf380d91b6a189e9c0548fc"
HEARING_HASH = "421ab9bea2e85f6d9350d1aaac4efd96f5094944cf838fd060ab3aabeb51d9a1"


def benchmark(path=None, *, floor=False):
    job = "2dfa0e02a4bffffdcf2ebe3f5cc41d7738bef425dd6c4f59224feb1f529647d8" if floor else HEARING
    audio_hash = (
        "18e23330708385c9a171d2b39ac6619433f1f1cdfd3c1c97d47595abe7fe347c"
        if floor
        else HEARING_HASH
    )
    start, length = (714000, 90000) if floor else (125000, 11998000)
    mode = "short" if floor else "hearing"
    folder = Path(path) if path else ROOT / "runs" / job
    raw = (folder / "normalized.json").read_bytes()
    result = json.loads(raw)
    req = result["request"]
    t = TARGETS["senate" if floor else "judiciary"]
    record = json.loads((t.folder / f"selections/{mode}.json").read_bytes())
    clip = record["samples"][0]
    require(
        record["mode"] == mode
        and len(record["samples"]) == (3 if floor else 1)
        and record["target"]["session_id"] == 2
        and clip["reason"].startswith("SB 63 " if floor else "HB 121 ")
        and record["target"]["meeting"] == t.meeting
        and record["target"]["day"] == t.day
        and record["target"]["asset"] == t.asset
        and record["target"]["code"] == t.code
        and req["asset"] == t.asset
        and req["audio_hash"] == audio_hash
        and req["job"] == job
        and req["provider"] == "elevenlabs"
        and req["model"] == "scribe_v3"
        and req["start_ms"] == start
        and req["duration_ms"] == length
        and all(
            clip[k] == req[k]
            for k in ("start_ms", "duration_ms", "asset", "source_hash", "audio_hash")
        ),
        "not the selected Judiciary hearing",
    )
    require(
        result["raw_hash"]
        == (
            "513d1eccbe2cf99ab58b47e6a1c0951815df99281295b08a915a0a4185df0016"
            if floor
            else "82470b915cdf72dbadc085ddac254cfa8c781632697a9b429abdadbb51d3a00d"
        )
    )
    evidence = (folder / (result["raw_hash"] + ".json")).read_bytes()
    require(
        digest(evidence) == result["raw_hash"]
        and sha(t.folder / (audio_hash + ".flac")) == audio_hash
    )
    expected = normalize(req, evidence)
    require(all(result[k] == v for k, v in expected.items()), "changed normalized input")
    labels: dict = {}
    turns = []
    for i, row in enumerate(result["turns"], 1):
        require(start <= row["start_ms"] <= row["end_ms"] <= start + length)
        label = row["cluster"]
        turns.append(
            {
                "id": i,
                "speaker": labels.setdefault(label, len(labels) + 1) if label else None,
                "first_word": row["refs"][0],
                "word_count": len(row["refs"]),
                **{k: row[k] for k in ("text", "start_ms", "end_ms")},
            }
        )
    return {
        "environment": "benchmark",
        "asset": t.asset,
        "revision": job,
        "normalized": digest(raw),
        "context_revision": None,
        "meeting": {
            "key": f"mtleg:standing:session-2:{t.meeting}",
            "session_id": 2,
            "legislature_id": None,
            "day": t.day,
            "kind": "standing",
            "code": t.code,
            "title": "Senate floor" if floor else "House Judiciary",
            "links": [] if floor else [496],
        },
        "sections": [],
        "turns": turns,
        "clusters": labels,
        "origin": start,
        "duration_ms": req["duration_ms"],
        "audio": audio_hash + ".flac",
        "player": t.player,
    }


def archive(db, s, asset):
    from .tracker import load, navigation

    key, ref, rev, doc = load(db, s, asset)
    nav = navigation(db, key, asset, rev, doc)
    m = selection(db, s, asset)
    meeting = {
        k: m[k] for k in ("key", "session_id", "legislature_id", "day", "kind", "code", "title")
    }
    meeting["links"] = [
        r[0]
        for r in db.execute(
            "SELECT link_id FROM meeting_asset_links WHERE meeting=? AND asset=? ORDER BY link_id",
            (key, asset),
        )
    ]
    meta = json.loads(
        db.execute(
            "SELECT manifest FROM archive_audio WHERE asset=? AND revision=?",
            (asset, doc.audio.manifest_revision),
        ).fetchone()[0]
    )
    require(
        fingerprint(meta) == doc.audio.manifest_revision
        and meta["file"] in (doc.audio.audio_hash + ".m4a", doc.audio.audio_hash + ".flac")
    )
    return {
        "environment": s.environment,
        "asset": asset,
        "revision": rev,
        "normalized": doc.asr.normalized_hash,
        "context_revision": nav.context_revision,
        "meeting": meeting,
        "sections": [v.model_dump() for v in nav.sections],
        "turns": [t.model_dump() for t in doc.turns],
        "clusters": {v.cluster_id: v.speaker_id for v in doc.speakers},
        "origin": 0,
        "duration_ms": doc.audio.duration_ms,
        "audio": meta["file"],
        "player": ref.source_video_url.split("?")[0],
    }


def propose(db, source, minutes=20, pin=None, clock=None):
    historical = source["environment"] == "benchmark"
    session = source["meeting"]["session_id"]
    if not historical and session:
        row = db.execute(
            "SELECT current FROM reference_sync WHERE session=?", (session,)
        ).fetchone()
        if not pin and row:
            pin = row[0]
    pair = references.snapshot(db, pin) if pin else None
    stale = {"roster": True, "bills": True}
    if pair:
        for k, limit in (("roster", 86400), ("bills", minutes * 120)):
            age = (
                (clock or datetime.now(UTC))
                - references.instant(pair["manifest"][k]["observed_at"])
            ).total_seconds()
            stale[k] = not historical and not 0 <= age <= limit
    data = source | {
        "manifest": pair["manifest"] if pair else None,
        "pair": pin,
        "stale": stale,
        "algorithm": attribution.VERSION,
        "minutes": minutes,
    }
    run = fingerprint(data)
    if db.execute("SELECT 1 FROM attribution_runs WHERE id=?", (run,)).fetchone():
        return run
    previous = db.execute(
        "SELECT predictions FROM attribution_runs WHERE asset=? AND revision=? ORDER BY rowid DESC LIMIT 1",
        (source["asset"], source["revision"]),
    ).fetchone()
    predictions = attribution.infer(
        source, pair, stale, json.loads(previous[0]) if previous else None
    )
    if previous:
        prior_groups = {g["turns"][0]: g["dependency"] for g in json.loads(previous[0])["groups"]}
        predictions["hints"]["recheck_exchanges"] = [
            g["exchange"]
            for g in predictions["groups"]
            if g["dependency"] != prior_groups.get(g["turns"][0])
        ]
    with db:
        db.execute(
            "INSERT OR IGNORE INTO attribution_runs VALUES(?,?,?,?,?,?,?)",
            (
                run,
                source["asset"],
                source["revision"],
                pin,
                canonical(data),
                canonical(predictions),
                now(),
            ),
        )
        if not historical and session and predictions["hints"]["missing_bills"]:
            db.execute(
                "INSERT OR IGNORE INTO reference_refresh VALUES(?,?,?)",
                (session, now(), "missing numeric bill"),
            )
    return run


def frozen(db, run):
    row = db.execute("SELECT * FROM attribution_runs WHERE id=?", (run,)).fetchone()
    require(row, "unknown attribution run")
    data = json.loads(row["input"])
    require(fingerprint(data) == run, "changed input")
    return data, json.loads(row["predictions"])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Edit(Strict):
    action: Literal["confirm", "correct", "reject", "unknown", "split", "link", "undo", "mixed"]
    turns: list[int] = Field(min_length=1)
    identity: str | None = None
    local_name: str | None = None
    reason: str = Field(min_length=1)
    field: Literal[
        "identity",
        "organization",
        "role",
        "stance",
        "occurrence",
        "capacity",
        "scope",
        "name",
        "spelling",
        "display_name",
    ] = "identity"
    event: int | None = None
    value: str | None = None
    words: tuple[int, int] | None = None


class Batch(Strict):
    version: Literal[1]
    run: str
    previous: int = Field(ge=0)
    reviewer: str = Field(min_length=1)
    seconds: int = Field(ge=0)
    edits: list[Edit] = Field(min_length=1)

    @model_validator(mode="after")
    def valid(self):
        require(
            self.reviewer.strip() and all(e.reason.strip() for e in self.edits),
            "reviewer and reason required",
        )
        return self


def history(db, run):
    return db.execute(
        "SELECT * FROM attribution_reviews WHERE run=? ORDER BY version", (run,)
    ).fetchall()


def decisions(rows):
    stacks: dict = {}
    for row in rows:
        for edit in json.loads(row["edits"]):
            for t in edit["turns"]:
                key = (t, edit["field"], edit["event"])
                stack = stacks.setdefault(key, [])
                if edit["action"] == "undo":
                    require(stack, "nothing to undo")
                    stack.pop()
                else:
                    stack.append(edit | {"version": row["version"]})
    return {k: v[-1] for k, v in stacks.items() if v}


def submit(db, raw):
    # Pydantic alone would silently keep the last duplicate JSON key.
    parsed = references.parse(raw.encode() if isinstance(raw, str) else raw)
    require(
        isinstance(parsed, dict) and type(parsed.get("version")) is int, "invalid review version"
    )
    batch = Batch.model_validate_json(raw)
    with db:
        db.execute("BEGIN IMMEDIATE")
        source, p = frozen(db, batch.run)
        rows = history(db, batch.run)
        require(batch.previous == len(rows), "stale decision version")
        previous = decisions(rows)
        groups = {t: g for g in p["groups"] for t in g["turns"]}
        seen: set[tuple] = set()
        for edit in batch.edits:
            require(
                len(set(edit.turns)) == len(edit.turns) and set(edit.turns) <= groups.keys(),
                "unknown turn",
            )
            keys = {(t, edit.field, edit.event) for t in edit.turns}
            require(not seen.intersection(keys), "overlapping edits")
            seen.update(keys)
            if edit.local_name is not None:
                require(
                    edit.field == "identity"
                    and edit.action in ("correct", "link", "split")
                    and edit.identity is None
                    and edit.local_name.strip(),
                    "invalid private name",
                )
                edit.identity = (
                    "witness:"
                    + fingerprint([batch.run, batch.previous, edit.turns, edit.local_name])[:24]
                )
            if edit.field != "identity":
                require(edit.event and 1 <= edit.event <= len(p["events"]))
                e = p["events"][(edit.event or 0) - 1]
                if edit.field == "display_name":
                    options = e.get("spellings", {})
                    require(
                        options
                        and edit.turns == [e["turn"]]
                        and not edit.words
                        and edit.value is None
                        and (
                            (edit.action == "correct" and edit.identity in options)
                            or (edit.action in ("reject", "undo") and edit.identity is None)
                        ),
                        "invalid spelling decision",
                    )
                    continue
                require(
                    e["type"] == "testimony"
                    and [e["turn"]] == edit.turns
                    and edit.identity is None
                    and edit.action in ("confirm", "correct", "reject", "unknown", "undo")
                    and not edit.words
                )
                if edit.action == "correct":
                    require(edit.value and edit.value.strip())
                    options = {
                        "capacity": {"personal", "organization", "role", "unknown"},
                        "scope": {"amendment", "bill", "unknown"},
                        "stance": {
                            "support",
                            "opposition",
                            "informational",
                            "conditional",
                            "mixed",
                            "unknown",
                        },
                    }
                    if edit.field in options:
                        require(edit.value in options[edit.field])
                    if edit.field == "occurrence":
                        require(edit.value in {s["id"] for s in source["sections"]})
                else:
                    require(edit.value is None)
                continue
            require(edit.event is None and edit.value is None)
            if edit.action in ("unknown", "undo", "mixed"):
                require(edit.identity is None)
            else:
                require(edit.local_name or edit.identity in p["people"], "unknown candidate")
            if edit.action != "undo":
                require(
                    all(previous.get(k, {}).get("action") != "mixed" for k in keys),
                    "undo mixed flag first",
                )
            if edit.words:
                require(edit.action == "mixed" and len(edit.turns) == 1)
                t = source["turns"][edit.turns[0] - 1]
                require(
                    t["first_word"]
                    <= edit.words[0]
                    < edit.words[1]
                    <= t["first_word"] + t["word_count"]
                )
            if edit.action in ("unknown", "undo", "reject", "mixed"):
                continue
            require(not set(edit.turns).intersection(p["mixed"]), "mixed turn cannot be named")
            for tid in edit.turns:
                g = groups[tid]
                if edit.action == "confirm":
                    require(
                        g["variants"]["recognition"]["identity"] == edit.identity,
                        "confirm requires a proposal",
                    )
                if g["speaker"] is None:
                    require(len(edit.turns) == 1, "review unclustered turns individually")
                elif g["conflict"]:
                    require(
                        edit.action == "split" and set(edit.turns) < set(g["turns"]),
                        "split conflicting clusters first",
                    )
            if edit.action == "link":
                require(
                    len({groups[i]["speaker"] for i in edit.turns}) > 1, "select several speakers"
                )
        version = len(rows) + 1
        db.execute(
            "INSERT INTO attribution_reviews VALUES(?,?,?,?,?,?,?)",
            (
                batch.run,
                version,
                batch.previous,
                batch.reviewer,
                now(),
                batch.seconds,
                canonical([e.model_dump() for e in batch.edits]),
            ),
        )
        effective = decisions(history(db, batch.run))
        corrected_names(source, p, effective)
        # No sequence of separate edits may silently rejoin conflicting speakers.
        for g in p["groups"]:
            if g["conflict"]:
                names = {
                    e.get("identity")
                    if e.get("action") in ("confirm", "correct", "split", "link")
                    else None
                    for t in g["turns"]
                    for e in [effective.get((t, "identity", None), {})]
                }
                require(len(names) > 1 or names == {None}, "unresolved cluster conflict")
    return version


def corrected_names(source, p, effective):
    """Build a private reading copy from individually approved name spans."""
    spans: dict = {}
    for (tid, field, event), edit in effective.items():
        if field != "display_name" or edit["action"] != "correct":
            continue
        e = p["events"][event - 1]
        spans.setdefault(tid, []).append(
            (e["offset"], e["value"], e["spellings"][edit["identity"]])
        )
    copies = {}
    for tid, edits in spans.items():
        text = source["turns"][tid - 1]["text"]
        limit = len(text)
        for start, old, new in sorted(edits, reverse=True):
            end = start + len(old)
            require(
                0 <= start and end <= limit and text[start:end] == old,
                "invalid or overlapping name spans",
            )
            text = text[:start] + new + text[end:]
            limit = start
        copies[tid] = text
    return copies


def mapping(source, p, rows):
    current = decisions(rows)
    partitions: dict = {}
    for t in source["turns"]:
        tid = t["id"]
        e = current.get((tid, "identity", None))
        identity = (
            e["identity"]
            if e
            and e["action"] in ("confirm", "correct", "split", "link")
            and tid not in p["mixed"]
            else None
        )
        key = ("named", identity) if identity else ("unknown", t["speaker"])
        partitions.setdefault(key, []).append(t)
    used = set()
    extra = max([t["speaker"] or 0 for t in source["turns"]] + [0])
    result = []
    for (kind, key), turns in sorted(partitions.items(), key=lambda item: item[0][0] == "named"):
        identity = key if kind == "named" else None
        sources = {t["speaker"] for t in turns}
        options = sorted(s for s in sources if s and s not in used)
        if options:
            number = options[0]
        elif not identity and key is None:
            number = None
        else:
            extra += 1
            number = extra
        used.add(number)
        for t in turns:
            tid = t["id"]
            e = current.get((tid, "identity", None))
            result.append(
                {
                    "turn": tid,
                    "source": t["speaker"],
                    "local_name": e.get("local_name") if e else None,
                    "speaker": number,
                    "identity": identity,
                    "status": "verified" if identity else "unknown",
                    "decision": e["version"] if e else None,
                }
            )
    return sorted(result, key=lambda r: r["turn"])


def activate(db, run, version):
    with db:
        db.execute("BEGIN IMMEDIATE")
        source, p = frozen(db, run)
        rows = history(db, run)
        require(0 < version <= len(rows), "unknown review version")
        assignments = mapping(source, p, rows[:version])
        for assignment in assignments:
            person = p["people"].get(assignment["identity"])
            if person and person["kind"] == "legislator" and person["eligible"]:
                assignment["display"] = {k: person[k] for k in ("id", "name", "role", "district")}
        release = fingerprint([run, version, assignments])
        require(
            not db.execute(
                "SELECT 1 FROM attribution_revoked WHERE release=?", (release,)
            ).fetchone(),
            "revoked release",
        )
        pair = (source["asset"], source["revision"])
        db.execute(
            "INSERT OR IGNORE INTO attribution_releases VALUES(?,?,?,?,?,?,?)",
            (release, *pair, run, version, canonical(assignments), now()),
        )
        db.execute("INSERT OR REPLACE INTO attribution_heads VALUES(?,?,?)", (*pair, release))
    return release


def revoke(db, release, reason):
    require(reason.strip(), "reason required")
    with db:
        db.execute("INSERT INTO attribution_revoked VALUES(?,?,?)", (release, reason, now()))
        db.execute("DELETE FROM attribution_heads WHERE release=?", (release,))
