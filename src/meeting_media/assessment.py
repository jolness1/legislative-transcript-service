"""Evaluate frozen predictions. Independent labels never feed the rules."""

import json
from collections import Counter, defaultdict
from typing import Literal

from pydantic import Field

from .assignments import Strict, corrected_names, decisions, frozen, history, mapping
from .attribution import LEVELS, norm
from .metrics import ratio
from .references import require


class Label(Strict):
    turn: int
    person: str | None = None
    name: str | None = None
    identity: str | None = None
    kind: Literal["legislator", "staff", "witness", "unknown"] = "unknown"
    exclude: str | None = None


class Reference(Strict):
    version: Literal[1]
    run: str
    labels: list[Label] = Field(default_factory=list)


def measure(turns, people, labels, predicted, clusters):
    assigned = correct = ms = assigned_ms = correct_ms = false_ms = known = 0
    errors = []
    by_person = defaultdict(set)
    by_cluster = defaultdict(set)
    seen = defaultdict(set)
    recovered = defaultdict(set)
    for tid, label in labels.items():
        t = turns[tid]
        duration = t["end_ms"] - t["start_ms"]
        ms += duration
        who = predicted.get(tid)
        person = label.person or label.identity
        if person and clusters.get(tid):
            by_person[person].add(clusters[tid])
            by_cluster[clusters[tid]].add(person)
        if who:
            assigned_ms += duration
        if not (label.identity or label.name):
            continue
        known += 1
        if person:
            seen[label.kind].add(person)
        if not who:
            continue
        assigned += 1
        if (
            who == label.identity
            if label.identity
            else norm(people[who]["name"]) == norm(label.name)
        ):
            correct += 1
            correct_ms += duration
            if person:
                recovered[label.kind].add(person)
        else:
            false_ms += duration
            errors.append(
                {
                    "turn": tid,
                    "start_ms": t["start_ms"],
                    "end_ms": t["end_ms"],
                    "predicted": who,
                    "expected": label.identity or label.name,
                }
            )
    return {
        "reviewed": len(labels),
        "identifiable": known,
        "proposed_on_identifiable": assigned,
        "correct": correct,
        "precision": ratio(correct, assigned),
        "recall": ratio(correct, known),
        "abstentions": sum(not predicted.get(i) for i in labels),
        "false_names": len(errors),
        "false_seconds": false_ms / 1000,
        "errors": errors,
        "reviewed_ms": ms,
        "attributed_ms": assigned_ms,
        "correct_ms": correct_ms,
        "duration_coverage": ratio(assigned_ms, ms),
        "correct_duration_coverage": ratio(correct_ms, ms) if known else None,
        "merged_clusters": sum(len(v) > 1 for v in by_cluster.values()) if by_cluster else None,
        "split_people": sum(len(v) > 1 for v in by_person.values()) if by_person else None,
        "people": {
            k: {
                "recovered": len(recovered[k]),
                "known": len(ids),
                "rate": ratio(len(recovered[k]), len(ids)),
            }
            for k, ids in seen.items()
        },
    }


def testimony_report(predictions, current):
    """Keep claims tied to their exchange. A role never verifies representation."""
    result = []
    for e in predictions["events"]:
        if e["type"] != "testimony":
            continue
        fields = {}
        for key, value in (e["value"] | {"occurrence": e["occurrence"]}).items():
            decision = current.get((e["turn"], key, e["id"]))
            status = decision["action"] if decision else "unreviewed"
            fields[key] = {
                "extracted": value,
                "status": status,
                "reviewed": decision["value"]
                if status == "correct"
                else value
                if status == "confirm"
                else None,
            }
        result.append(
            {
                "event": e["id"],
                "start_turn": e["turn"],
                "end_turn": e.get("end_turn", e["turn"]),
                "start_ms": e["start_ms"],
                "end_ms": e["end_ms"],
                "bill_id": e["bill_id"],
                "fields": fields,
            }
        )
    return result


def report(db, run, raw=None):
    source, p = frozen(db, run)
    ref = Reference.model_validate_json(raw) if raw else Reference(version=1, run=run)
    require(ref.run == run, "wrong independent labels")
    turns = {t["id"]: t for t in source["turns"]}
    require(
        len({l.turn for l in ref.labels}) == len(ref.labels)
        and all(l.turn in turns for l in ref.labels)
    )
    labels = {l.turn: l for l in ref.labels if not l.exclude}
    rows = history(db, run)
    testimony = testimony_report(p, decisions(rows))
    result = {
        "run": run,
        "group_unit": "exchange" if any("exchange" in g for g in p["groups"]) else "cluster",
        "testimony": testimony,
        "organization_claims": sum(
            bool(e["fields"]["organization"]["extracted"]) for e in testimony
        ),
        "legislator_leads": [
            {
                "turns": g["turns"],
                "identity": c["identity"],
                "name": p["people"][c["identity"]]["name"],
                "evidence": c["support"],
                "contrary": c["contrary"],
                "features": c["features"],
                "proposed": g["variants"]["recognition"]["identity"] == c["identity"],
            }
            for g in p["groups"]
            for c in g["variants"]["recognition"]["alternatives"]
            if p["people"][c["identity"]]["kind"] == "legislator"
        ],
        "algorithm": source["algorithm"],
        "context_revision": source["context_revision"],
        "name_suggestions": sum(bool(e.get("spellings")) for e in p["events"]),
        "corrected_turns": corrected_names(source, p, decisions(rows)),
        "clusters_with_roster_leads": len(
            {
                g["speaker"]
                for g in p["groups"]
                if any(
                    p["people"][c["identity"]]["kind"] != "witness"
                    for c in g["variants"]["recognition"]["alternatives"]
                )
            }
        ),
        "source": source["revision"],
        "snapshot": source["pair"],
        "hints": p["hints"],
        "stale": source["stale"],
        "policy": "Whole turns. Sum each reviewed turn once, including concurrent speakers. Zero-width turns contribute no duration. Anonymous references only score segmentation. Names require an independent name or typed ID. Distinct people require independent person keys or typed IDs.",
        "turns": len(turns),
        "unreviewed": len(turns) - len(ref.labels),
        "reviewed": len(labels),
        "excluded": {l.turn: l.exclude for l in ref.labels if l.exclude},
        "labels": len(source["clusters"]),
        "dispositions": dict(Counter(g["variants"]["recognition"]["status"] for g in p["groups"])),
        "decisions": sum(len(json.loads(r["edits"])) for r in rows),
        "review_minutes_per_hour": sum(r["seconds"] for r in rows) * 60000 / source["duration_ms"]
        if rows
        else None,
        "variants": {},
    }
    for level in LEVELS:
        names = {
            t: g["variants"][level]["identity"]
            for g in p["groups"]
            for t in g["turns"]
            if t not in p["mixed"]
        }
        result["variants"][level] = measure(
            turns, p["people"], labels, names, {k: t["speaker"] for k, t in turns.items()}
        ) | {
            "by_class": {
                kind: measure(
                    turns,
                    p["people"],
                    {i: v for i, v in labels.items() if v.kind == kind},
                    names,
                    {k: t["speaker"] for k, t in turns.items()},
                )
                for kind in sorted({v.kind for v in labels.values()})
            },
            "proposed_ms": sum(
                turns[i]["end_ms"] - turns[i]["start_ms"] for i, v in names.items() if v
            ),
            "total_ms": sum(t["end_ms"] - t["start_ms"] for t in turns.values()),
            "proposed_turns": sum(bool(v) for v in names.values()),
            "total_abstentions": len(turns) - sum(bool(v) for v in names.values()),
        }
    reviewed = mapping(source, p, rows)
    result["reviewed_mapping"] = (
        measure(
            turns,
            p["people"]
            | {m["identity"]: {"name": m["local_name"]} for m in reviewed if m["local_name"]},
            labels,
            {m["turn"]: m["identity"] for m in reviewed},
            {m["turn"]: m["speaker"] for m in reviewed},
        )
        if rows
        else None
    )
    return result


def compare(db, run, baseline, raw=None):
    current, _ = frozen(db, run)
    prior, _ = frozen(db, baseline)
    require(
        all(
            current[k] == prior[k]
            for k in (
                "environment",
                "asset",
                "revision",
                "normalized",
                "turns",
                "origin",
                "duration_ms",
            )
        ),
        "different recording or segmentation",
    )

    def labels(target):
        if not raw:
            return None
        ref = Reference.model_validate_json(raw)
        require(ref.run in (run, baseline), "unrelated independent labels")
        require(
            all(not (l.identity or "").startswith("witness:") for l in ref.labels),
            "use independent names or person codes for local witnesses",
        )
        return ref.model_copy(update={"run": target}).model_dump_json()

    return {
        "baseline": report(db, baseline, labels(baseline)),
        "current": report(db, run, labels(run)),
    }
