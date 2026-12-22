"""Score private annotations and export an allowlisted diagnostic summary."""

import json
from collections import Counter, defaultdict
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from .bill_display import format_bills
from .comparison import FIELDS, review
from .highlights import resolve_flags
from .ingest import fingerprint, write
from .metrics import edits, intersect, ratio, speaker_metrics, tokens
from .store import canonical


def count(value):
    if not str(value).isdigit():
        raise ValueError("expected a nonnegative integer")
    return int(value)


def reference(case, text):
    turns: list[dict] = []
    gaps: list[dict] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        a, b, speaker, words = (s.strip() for s in line.split("|", 3))
        start, end = int(a), int(b)
        if not (case["start_ms"] <= start < end <= case["end_ms"] and speaker and tokens(words)):
            raise ValueError("check turn bounds, speaker and text for " + case["id"])
        turn = {
            "start_ms": start,
            "end_ms": end,
            "speaker": None if speaker == "?" else speaker,
            "text": words,
        }
        (gaps if words == "[inaudible]" else turns).append(turn)
    if any(intersect(t, g) for t in turns for g in gaps):
        raise ValueError("split speech around inaudible intervals")
    return sorted(turns, key=lambda t: t["start_ms"]), gaps


def score(cases, mapping, annotations):
    if annotations is not None and annotations["bindings"] != [m["binding"] for m in mapping]:
        raise ValueError("annotation revision mismatch, regenerate review")
    values = annotations["values"] if annotations is not None else {}
    counts = {}
    for name in {c["name"] for c in cases}:
        n = count(values.get(name + ":count", 0))
        if n:
            counts[name] = {"people": n, "confirmed": values.get(name + ":confirmed") is True}
    windows = []
    groups = defaultdict(list)
    speakers = defaultdict(list)
    for case, m in zip(cases, mapping, strict=True):
        prefix = case["id"] + ":"
        state = values.get(prefix + "state", "Pending")
        info = {k: case[k] for k in ("name", "id", "category", "start_ms", "end_ms")}
        info.update(state=state, note=values.get(prefix + "note", ""), scores={})
        windows.append(info)
        if state == "Exclude" and not info["note"].strip():
            raise ValueError("give a reason for exclusion")
        if state == "Exclude":
            continue
        info["flags"] = resolve_flags(case, m, values.get(prefix + "flags", []))
        info["feedback"] = {}
        for key, p in m["providers"].items():
            tag = prefix + key + ":"
            critical = {f: values.get(tag + f, "unscored") for f in FIELDS}
            if not set(critical.values()) <= {"unscored", "correct", "wrong", "omitted"}:
                raise ValueError("invalid critical field tag")
            info["feedback"][p] = {
                "critical": critical,
                "missed": count(values.get(tag + "missed", 0)),
                "hallucinations": count(values.get(tag + "hallucinations", 0)),
            }
        if state in ("Pending", "Reviewed"):
            continue
        turns, gaps = reference(case, values.get(prefix + "turns", ""))
        if state != ("Speech" if turns else "No speech") or (not turns and gaps):
            raise ValueError("check speech status and reference, exclude fully inaudible windows")
        verified = count(values.get(prefix + "verified", 0))
        if verified > len(turns) or (verified and not values.get(prefix + "identity", "").strip()):
            raise ValueError("supply identity evidence for verified turns")
        info["inaudible"] = [[g["start_ms"], g["end_ms"]] for g in gaps]
        ref = tokens(" ".join(t["text"] for t in turns))
        for key, p in m["providers"].items():
            flags = info["feedback"][p]
            units = [
                w | {"end_ms": min(case["end_ms"], w["end_ms"])}
                for w in case["candidates"][p]
                if not any(g["start_ms"] <= w["start_ms"] < g["end_ms"] for g in gaps)
            ]
            result = edits(ref, tokens(" ".join(w["text"] for w in units)))
            result.update(
                **flags,
                silence_insertions=0 if turns else result["I"],
                verified=verified,
                turns=len(turns),
            )
            info["scores"][p] = result
            groups[case["category"], p].append(result)
            if p != "CC":
                speakers[case["jobs"][p], case["category"]].append(
                    (turns, units, values.get(prefix + "full") is True and not gaps)
                )
    aggregates = []
    for (category, p), rows in sorted(groups.items()):
        totals = {
            k: sum(r[k] for r in rows)
            for k in (
                "N",
                "S",
                "D",
                "I",
                "missed",
                "hallucinations",
                "silence_insertions",
                "verified",
                "turns",
            )
        }
        aggregates.append(
            dict(
                category=category,
                provider=p,
                windows=len(rows),
                **totals,
                wer=ratio(sum(totals[k] for k in "SDI"), totals["N"]),
                deletion_rate=ratio(totals["D"], totals["N"]),
                critical={f: dict(Counter(r["critical"][f] for r in rows)) for f in FIELDS},
                named_precision=None,
                named_recall=ratio(0, totals["verified"]),
                abstention=ratio(totals["turns"], totals["turns"]),
            )
        )
    return {
        "speaker_counts": counts,
        "windows": windows,
        "aggregate": aggregates,
        "status": dict(Counter(w["state"] for w in windows)),
        "speakers": [
            dict(job=j, category=c, **speaker_metrics(s)) for (j, c), s in speakers.items()
        ],
    }


def economics(runs):
    rows = []
    projections = {}
    for job, r in runs.items():
        req = r["request"]
        p = req["provider"]
        projections[p] = {str(h): round(h * req["usd_per_hour"], 2) for h in (1000, 3000, 5000)}

        def elapsed(start, end, row=r):
            if row.get(start) and row.get(end):
                return round(row[end] - row[start], 3)
            return None

        rows.append(
            dict(
                job=job,
                provider=p,
                state=r["state"],
                duration_ms=req["duration_ms"],
                estimated_usd=req["estimated_micros"] / 1e6,
                queue_seconds=elapsed("acknowledged", "processing"),
                inference_seconds=elapsed("processing", "completed"),
                wall_seconds=elapsed("created", "updated") if r["state"] == "complete" else None,
                **{
                    k: r.get(k)
                    for k in (
                        "labels",
                        "timing",
                        "upload_seconds",
                        "submit_seconds",
                        "normalized_seconds",
                        "poll_retries",
                        "actual_usd",
                    )
                },
            )
        )
    return {"jobs": rows, "annual_usd": projections}


def feedback_lines(windows):
    groups = defaultdict(list)
    details = []
    for i, w in enumerate(windows, 1):
        for p, r in w.get("feedback", {}).items():
            fields = r["critical"]
            if (
                all(v == "unscored" for v in fields.values())
                and not r["missed"]
                and not r["hallucinations"]
            ):
                continue
            groups[p, w["category"]].append(r)
            errors = [f"{f} {v}" for f, v in fields.items() if v in ("wrong", "omitted")]
            if r["missed"]:
                errors.append(f"{r['missed']} missed")
            if r["hallucinations"]:
                errors.append(f"{r['hallucinations']} invented")
            if errors:
                details.append(
                    f"- Clip {i} · {w['name']} {w['start_ms']} ms · {p} · " + ", ".join(errors)
                )
    if not groups:
        return []
    lines = [
        "## Explicit worksheet feedback",
        "Counts reflect entered flags, including those on draft references. Blank fields and default zeros do not establish accuracy. Names refer to words spoken. Speaker identity is separate.",
        "",
        "| Provider | Set | Clips with feedback | Bills correct / rated | Names correct / rated | Missed clauses flagged | Invented passages flagged |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]

    def rated(rows, field):
        vals = [r["critical"][field] for r in rows]
        return f"{vals.count('correct')} / {len(vals) - vals.count('unscored')}"

    for (p, category), rows in sorted(groups.items()):
        lines.append(
            f"| {p} | {category} | {len(rows)} | {rated(rows, 'bill')} | {rated(rows, 'name')} | {sum(r['missed'] for r in rows)} | {sum(r['hallucinations'] for r in rows)} |"
        )
    return lines + ["", *details, ""]


def reading_copy(cases, mapping):
    lines = ["Private reading copy · bill numbers formatted · unverified speaker labels"]
    for i, (case, m) in enumerate(zip(cases, mapping, strict=True), 1):
        lines.append(f"\nClip {i} · {case['name']} · {case['start_ms']} ms")
        for label, provider in m["providers"].items():
            if provider == "CC":
                continue
            lines.append(f"\n{label} · {provider}")
            turns: list[list] = []
            for w in case["candidates"][provider]:
                if not turns or turns[-1][1] != w["cluster"] or w["start_ms"] - turns[-1][2] > 1500:
                    turns.append([w["start_ms"], w["cluster"], w["end_ms"], []])
                turns[-1][2] = w["end_ms"]
                turns[-1][3].append(w["text"])
            for start, cluster, _, words in turns:
                who = (cluster or "?").rsplit(":", 1)[-1]
                lines.append(f"{start} · {who} · " + format_bills(" ".join(words)))
    return "\n".join(lines) + "\n"


def flag_lines(windows):
    from .captions import stamp

    lines = []
    counts: Counter[tuple] = Counter()
    for i, w in enumerate(windows, 1):
        for f in w.get("flags", []):
            counts[f["provider"], f["kind"]] += 1
            lines.append(f"- Clip {i} · {stamp(f['start_ms'])} · {f['provider']} · {f['kind']}")
            for label, key in (("Original", "text"), ("Correction", "correction")):
                if f[key]:
                    safe = " ".join(f[key].split()).replace("`", "ˋ")
                    lines.append(f"  - {label} `{safe}`")
    if not lines:
        return []
    return [
        "## Flagged passages",
        "Counts describe marked passages only. Multiple flags may refer to the same passage.",
        "",
        *[f"- {p} · {kind} · {n}" for (p, kind), n in sorted(counts.items())],
        "",
        *lines,
        "",
    ]


def markdown(results):
    status = " · ".join(f"{n} {state.lower()}" for state, n in results["status"].items())
    lines = [
        "# Private audio comparison",
        f"Mode {results['mode']} · seed {results['seed']} · {status}",
        "",
        "Review status and verbatim reference completeness are separate. Compare flagged passages against the audio. Caption file completeness cannot establish speech coverage.",
        "",
        "## Sources",
        *[
            f"- {name} · {m['segment_count']} segments · {m['acquisition'].get('duration_ms', '—')} ms · {m['acquisition'].get('timeline', 'unverified')} alignment"
            for name, m in results["manifest"].items()
        ],
        "",
        *flag_lines(results["windows"]),
        *feedback_lines(results["windows"]),
        "## Verified reference scores",
        "| Set | Source | Windows | Words | WER | Deletion | Missed clauses | Critical wrong or omitted | Invented |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|",
    ]

    def fmt(x):
        return "—" if x is None else f"{x:.2%}"

    for r in results["aggregate"]:
        bad = sum(v.get("wrong", 0) + v.get("omitted", 0) for v in r["critical"].values())
        lines.append(
            f"| {r['category']} | {r['provider']} | {r['windows']} | {r['N']} | {fmt(r['wer'])} | {fmt(r['deletion_rate'])} | {r['missed']} | {bad} | {r['hallucinations']} |"
        )
    if not results["aggregate"]:
        lines.append(
            "\nNo complete verbatim references submitted. Word error and deletion rates are unavailable."
        )
    lines.extend(["", "## Largest edit counts and material errors"])
    worst = []
    for w in results["windows"]:
        for p, s in w["scores"].items():
            bad = [k for k, v in s["critical"].items() if v in ("wrong", "omitted")]
            if s["errors"] or bad or s["missed"] or s["hallucinations"]:
                worst.append(
                    (
                        len(s["errors"]),
                        f"- {w['name']} {w['start_ms']} ms · {p} · {len(s['errors'])} edits · {s['missed']} missed clauses · {s['hallucinations']} invented · {', '.join(bad)}",
                    )
                )
    lines.extend(line for _, line in sorted(worst, reverse=True))
    lines.extend(
        [
            "",
            "## Speaker evidence",
            "Anonymous labels apply to one job. Pair and short-turn results are proxies. DER includes overlap with zero collar only for fully annotated windows. No identity predictions.",
        ]
    )
    for name, record in results["speaker_counts"].items():
        status = "confirmed" if record["confirmed"] else "estimated"
        lines.append(f"- {name} · {record['people']} distinct speakers ({status})")
    for r in results["speakers"]:
        lines.append(
            f"- {r['job'][:10]} {r['category']} · {r['human_speakers']} people in {r['turns']} turns · {r['labels']} labels · {r['unassigned']} unassigned · merges {fmt(r['merge_rate'])} · splits or missing {fmt(r['split_or_missing_rate'])} · DER {fmt(r.get('der'))} · cpWER {fmt(r.get('cpwer'))}"
        )
    lines.extend(
        [
            "",
            "## Jobs",
            "| Job and target | Provider | Seconds of audio | State | Labels | Wall seconds | Estimated USD | Actual USD |",
            "|---|---|---:|---|---:|---:|---:|---:|",
        ]
    )
    for j in results["jobs"]:
        j = {k: ("—" if v is None else v) for k, v in j.items()}
        lines.append(
            f"| {j['job'][:10]} {j['target']} @ {j['start_ms']} ms | {j['provider']} | {j['duration_ms'] / 1000} | {j['state']} | {j['labels']} | {j['wall_seconds']} | {j['estimated_usd']} | {j['actual_usd']} |"
        )
    lines.extend(["", "## Estimated annual USD at 1,000 / 3,000 / 5,000 mono hours"])
    for p, rates in results["annual_usd"].items():
        lines.append(f"- {p} · " + " / ".join(map(str, rates.values())))
    lines.extend(
        [
            "",
            "See report.json for individual traces, exclusions, unknowns and timing. Missing values indicate unavailable evidence. Verify the crowded hearing speaker count manually. Provider label counts can reflect both split and merged speakers.",
        ]
    )
    return "\n".join(lines) + "\n"


def report(root, data, annotations=None):
    folder = review(root, data).parent
    mapping = json.loads((folder / "mapping.json").read_bytes())
    results = score(data["cases"], mapping, annotations) | economics(data["runs"])
    for j in results["jobs"]:
        req = data["runs"][j["job"]]["request"]
        j["start_ms"] = req["start_ms"]
        j["target"] = next(n for n, m in data["manifest"].items() if m["asset"] == req["asset"])
    results.update(seed=data["seed"], mode=data["mode"], manifest=data["manifest"])
    dest = folder / ("preview" if annotations is None else fingerprint(annotations))
    write(dest / "reading.txt", reading_copy(data["cases"], mapping).encode())
    write(dest / "report.json", canonical(results).encode())
    write(dest / "report.md", markdown(results).encode())
    public = {k: v for k, v in results.items() if k not in ("windows", "manifest")}
    public["requests"] = [r["request"] for r in data["runs"].values()]
    public["selection"] = [w["id"] for w in results["windows"]]
    public["sources"] = {
        n: {k: v[k] for k in ("asset", "item", "meeting", "segment_hashes")}
        for n, v in data["manifest"].items()
    }
    buf = BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as z:
        z.writestr("summary.json", canonical(public))
    write(dest / "diagnostics.zip", buf.getvalue())
    return dest
