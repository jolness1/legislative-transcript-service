"""Scoring for non-overlapping, recording-relative human review windows."""

import itertools
import math
import re
from collections import Counter, defaultdict
from statistics import median


def ratio(a, b):
    return a / b if b else None


def tokens(text):
    return re.findall(r"[^\W_]+", text.casefold().replace("’", "").replace("'", ""))


def edits(ref, hyp):
    """Levenshtein with deterministic substitution-first tie breaking and edit trace."""
    previous = list(range(len(hyp) + 1))
    trace = [bytearray([2] * len(previous))]
    for i, x in enumerate(ref, 1):
        row = [i]
        ops = bytearray([1])
        for j, y in enumerate(hyp, 1):
            options = (previous[j - 1] + (x != y), previous[j] + 1, row[-1] + 1)
            best = min(options)
            row.append(best)
            ops.append(options.index(best))
        previous = row
        trace.append(ops)
    counts = {"S": 0, "D": 0, "I": 0}
    errors = []
    i, j = len(ref), len(hyp)
    while i or j:
        op = trace[i][j]
        i -= op != 2
        j -= op != 1
        if op or ref[i] != hyp[j]:
            kind = "SDI"[op]
            counts[kind] += 1
            errors.append([kind, i, j, None if op == 2 else ref[i], None if op == 1 else hyp[j]])
    return {
        "N": len(ref),
        **counts,
        "errors": errors[::-1],
        "wer": ratio(len(errors), len(ref)),
        "deletion_rate": ratio(counts["D"], len(ref)),
    }


def assignment(cost):
    """Minimum cost one-to-one assignment using a square padded cost matrix."""
    n = len(cost)
    u, v, p, way = ([0] * (n + 1) for _ in range(4))
    for i in range(1, n + 1):
        p[0] = i
        j = 0
        best = [10**30] * (n + 1)
        used = set()
        while p[j]:
            used.add(j)
            for k in range(1, n + 1):
                if k in used:
                    continue
                cur = cost[p[j] - 1][k - 1] - u[p[j]] - v[k]
                if cur < best[k]:
                    best[k], way[k] = cur, j
            step, k = min((best[k], k) for k in range(1, n + 1) if k not in used)
            for m in range(n + 1):
                if m in used:
                    u[p[m]] += step
                    v[m] -= step
                else:
                    best[m] -= step
            j = k
        while j:
            p[j] = p[way[j]]
            j = way[j]
    return [(p[k] - 1, k - 1) for k in range(1, n + 1)]


def timing(errors):
    ordered = sorted(errors)
    if not ordered:
        return None
    return {
        "n": len(ordered),
        "median_ms": median(ordered),
        "p95_ms": ordered[math.ceil(0.95 * len(ordered)) - 1],
        "max_ms": ordered[-1],
    }


def intersect(a, b):
    return max(0, min(a["end_ms"], b["end_ms"]) - max(a["start_ms"], b["start_ms"]))


def speaker_metrics(samples):
    """One label namespace per provider job. Never match labels across jobs."""
    pairs = []
    errors = []
    overlap: Counter[tuple] = Counter()
    spans = []
    expected = defaultdict(list)
    predicted = defaultdict(list)
    full = True
    for turns, units, complete in samples:
        full &= complete
        points = sorted(
            {t[k] for seq in (turns, units) for t in seq for k in ("start_ms", "end_ms")}
        )
        for a, b in itertools.pairwise(points):
            active = {
                t["speaker"] for t in turns if t["speaker"] and t["start_ms"] <= a < t["end_ms"]
            }
            labels = {
                w["cluster"] for w in units if w["cluster"] and w["start_ms"] <= a < w["end_ms"]
            }
            spans.append((b - a, active, labels))
            for pair in itertools.product(active, labels):
                overlap[pair] += b - a
        for w in units:
            predicted[w["cluster"]].extend(tokens(w["text"]))
        for turn in turns:
            hits = [w for w in units if intersect(turn, w)]
            speaker = turn["speaker"]
            if not speaker:
                full = False
            expected[speaker].extend(tokens(turn["text"]))
            weights: Counter[str] = Counter()
            for w in hits:
                if w["cluster"] and speaker:
                    weights[w["cluster"]] += intersect(turn, w)
            cluster = weights.most_common(1)[0][0] if weights else None
            pairs.append((speaker, cluster, turn["end_ms"] - turn["start_ms"] <= 2000, bool(hits)))
            if hits:
                errors.append(abs(hits[0]["start_ms"] - turn["start_ms"]))
    ref = sorted(k for k in expected if k)
    hyp = sorted(k for k in predicted if k)
    size = max(len(ref), len(hyp))
    refs = ref + [None] * (size - len(ref))
    hyps = hyp + [None] * (size - len(hyp))
    match = {
        refs[i]: hyps[j]
        for i, j in assignment([[-overlap[a, b] for b in hyps] for a in refs])
        if refs[i] and hyps[j] and overlap[refs[i], hyps[j]]
    }
    same = assigned_same = shared = tp = far = consistent = 0
    for (i, (x, a, _, _)), (j, (y, b, _, _)) in itertools.combinations(enumerate(pairs), 2):
        if not x or not y:
            continue
        equal = a is not None and a == b
        same += x == y
        assigned_same += x == y and a is not None and b is not None
        shared += equal
        tp += x == y and equal
        if x == y and j > i + 1:
            far += 1
            consistent += equal
    short = [r for r in pairs if r[2] and r[0]]
    results = {
        "human_speakers": len(ref),
        "labels": len(hyp),
        "turns": len(pairs),
        "unassigned": sum(a is None for _, a, _, _ in pairs),
        "short_turns": len(short),
        "short_retention": ratio(sum(r[3] for r in short), len(short)),
        "short_correct": ratio(
            sum(bool(a and match.get(x) == a) for x, a, _, _ in short), len(short)
        ),
        "pair_precision": ratio(tp, shared),
        "pair_recall": ratio(tp, same),
        "merge_rate": ratio(shared - tp, shared),
        "split_rate": ratio(assigned_same - tp, assigned_same),
        "split_or_missing_rate": ratio(same - tp, same),
        "nonadjacent_consistency": ratio(consistent, far),
        "first_token_error": timing(errors),
    }
    if full and ref and None not in predicted:
        # Integrate active speaker sets over exact time spans. Collar 0, include overlaps.
        denominator = mistakes = 0
        for duration, active, labels in spans:
            denominator += duration * len(active)
            mistakes += duration * (
                max(len(active), len(labels)) - sum(match.get(k) in labels for k in active)
            )
        matrix = [[len(edits(expected[x], predicted[y])["errors"]) for y in hyps] for x in refs]
        results.update(
            der=ratio(mistakes, denominator),
            cpwer=ratio(
                sum(matrix[i][j] for i, j in assignment(matrix)), sum(map(len, expected.values()))
            ),
        )
    return results
