"""Pure, recording-scoped evidence extraction. Scores rank leads, never verify people."""

import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher

from .bill_display import WORD, format_bills, number
from .ingest import fingerprint
from .montana import MOUNTAIN
from .references import instant, require
from .testimony import QUOTED, claims

VERSION = "rules-4"
LEVELS = ("names", "district", "committee", "recognition")
PART = r"(?:[A-Z]\.|[A-Z][A-Za-z'’-]*)"
NAME = PART + r"(?:[ \t]+" + PART + r"){0,3}"
INTRO = re.compile(
    r"(?i:\b(?:my name(?: is|'s|’s)|I am|I'm|I’m|this is)\s+(?:(?:rep\.?|representative|senator|sen\.?)\s+)?)("
    + NAME
    + r")"
)
ADDRESS = re.compile(
    r"(?i:\b(?:senator|representative|rep\.|sen\.|mr\.|ms\.|mrs\.)\s+)(" + NAME + r")"
)
SPELL = re.compile(r"(?<![\w’'])(?:[A-Za-z][ -]){2,}[A-Za-z](?!\w)")
BARE = re.compile(
    r"(?:^|[.!?]\s+|(?i:for the record,? )|(?i:committee, ))("
    + NAME
    + r"),\s*(?:(?:uh|um),\s*)?(?=[A-Z]-[A-Z]-[A-Z])"
)
INTERLEAVED = re.compile(
    r"(?i:my name is )(" + PART + r"), [A-Z](?:-[A-Z]){2,}, (" + PART + r"), [A-Z](?:-[A-Z]){2,}"
)
DISTRICT = re.compile(
    r"\b(house|senate|h|s)\s*(?:district|d)\s+(" + WORD + r"(?:[ -]" + WORD + r"){0,3})",
    re.IGNORECASE,
)
RESET = re.compile(
    r"\b(?:recess|adjourn|roll call|correction|I meant|I am not|sorry|rather than|hand over the (?:chair|gavel)|take the chair|acting chair|next bill|new business)\b",
    re.IGNORECASE,
)
STOP = {
    "I",
    "The",
    "A",
    "House",
    "Senate",
    "Chair",
    "Madam",
    "Here",
    "In",
    "For",
    "From",
    "My",
    "Thank",
    "And",
    "We",
    "Mr",
    "Ms",
    "Good",
    "Representative",
    "Senator",
    "Committee",
}


def norm(s):
    return re.sub("[^a-z]", "", unicodedata.normalize("NFKD", s.casefold()))


def similar(a, b):
    # A consonant key retrieves weak leads only. Never use it for verification.
    def consonants(n):
        n = re.sub("ck|c|q", "k", n)
        return re.sub(r"(.)\1+", r"\1", re.sub("[aeiouywh]", "", n))

    key = consonants(a)
    return SequenceMatcher(None, a, b).ratio() >= 0.72 or (len(key) >= 5 and key == consonants(b))


def person_name(s):
    parts: list[str] = []
    for word in s.split():
        if word.rstrip(".") in STOP:
            break
        if not parts and word in ("Lieutenant", "Governor", "Attorney", "General"):
            continue
        parts.append(word.strip("."))
        if word.endswith(".") and len(word) > 2:
            break
    return " ".join(parts)


def context(source, pair, stale):
    m = source["meeting"]
    day = m["day"]
    people: dict = {}
    hints: dict = {"committee": "unavailable", "missing_bills": []}
    if not pair:
        return people, {}, hints
    meta = pair["manifest"]
    session = m["session_id"]
    interim = session is None
    require(
        (interim and m["kind"] == "nonstanding" and m["legislature_id"] == meta["legislature_id"])
        or session == meta["session_id"],
        "wrong reference scope",
    )
    r = pair["roster"]
    seen = instant(meta["roster"]["observed_at"]).astimezone(MOUNTAIN).date().isoformat()

    def current(t):
        if t["basis"] == "observed":
            return not interim or seen == day
        return (
            (not t["start"] or t["start"] <= day)
            and (not t["end"] or day < t["end"])
            and (not interim or bool(t["start"]) or seen <= day)
        )

    committees = [c for c in r["committees"] if c["kind"] == m["kind"] and c["code"] == m["code"]]
    floor = m["code"] in ("CWH", "CWS") or re.search(
        r"\bfloor\b|committee of the whole", m.get("title", ""), re.IGNORECASE
    )
    committee = committees[0]["id"] if len(committees) == 1 and not floor else None
    hints["committee"] = "floor" if floor else "ambiguous" if len(committees) > 1 else committee
    for kind, rows, links in [
        ("legislator", r["legislators"], r["memberships"]),
        ("staff", r["staff"], r["staff_memberships"]),
    ]:
        for p in rows:
            roles = [
                l
                for l in links
                if l["kind"] == m["kind"]
                and l["committee_id"] == committee
                and l[kind + "_id"] == p["id"]
                and current(l)
            ]
            if interim and not roles:
                continue
            terms = [t for t in (p["terms"] if kind == "legislator" else [p]) if current(t)]
            if not terms:
                continue
            term = terms[0] if len(terms) == 1 else {}
            chamber = term.get("chamber")
            role = {"H": "representative", "S": "senator"}.get(chamber or "")
            district = term.get("district")
            key = f"{kind}:{meta['session_id']}:{p['id']}"
            people[key] = {
                "kind": kind,
                "id": p["id"],
                "name": p["name"],
                "aliases": p.get("aliases", []),
                "role": role,
                "district": (chamber + "D " + str(district)) if chamber and district else None,
                "chamber": chamber,
                "number": district,
                "observed": any(t["basis"] == "observed" for t in terms),
                "membership_observed": any(l["basis"] == "observed" for l in roles),
                "competing_seat": len(terms) > 1,
                "member": bool(roles) and not stale["roster"],
                "roles": [l["role_code"] for l in roles],
                "eligible": kind == "legislator"
                and len(terms) == 1
                and term["basis"] == "effective"
                and not stale["roster"],
            }
    seats = defaultdict(list)
    for person in people.values():
        if person["district"]:
            seats[person["district"]].append(person)
    hints["competing_seats"] = sorted(seat for seat, rows in seats.items() if len(rows) > 1)
    for seat in hints["competing_seats"]:
        for person in seats[seat]:
            person.update(competing_seat=True, eligible=False)
    bills = {b["id"]: b for b in pair["bills"]["bills"]} if not interim else {}
    hints["missing_bills"] = sorted(
        {
            b["bill_id"]
            for s in source["sections"]
            for b in s["bills"]
            if b["session_id"] == session and b["bill_id"] not in bills
        }
    )
    return people, {} if stale["bills"] else bills, hints


def occurrence(source, t):
    rows = [
        s
        for s in source["sections"]
        if s["start_ms"] is not None
        and s["end_ms"] is not None
        and s["start_ms"] <= t["start_ms"] < s["end_ms"]
    ]
    if len(rows) != 1:
        return None, None
    s = rows[0]
    if (
        s["alignment"] not in ("estimated", "verified")
        or t["start_ms"] < s["start_ms"] + 10000
        or t["end_ms"] > s["end_ms"] - 10000
        or len(s["bills"]) != 1
        or s["bills"][0]["session_id"] != source["meeting"]["session_id"]
    ):
        return s["id"], None
    return s["id"], s["bills"][0]["bill_id"]


def testimony(text):
    return claims(text)[0]


def extract_exchanges(source):
    events: list[dict] = []
    previous = None
    last_occ = None
    chair = None
    last_end = None
    exchange = 0
    last_speaker = None
    exchanges: dict = defaultdict(list)
    for t in source["turns"]:
        text = t["text"]
        who = t["speaker"]
        occ, bill = occurrence(source, t)
        quoted = QUOTED.search(text)
        reset = RESET.search(text)
        if (
            who is None
            or who != last_speaker
            or last_end is None
            or reset
            or re.search(
                r"(?i)^(?:thank you[.,] )?(?:next (?:proponent|opponent|speaker)|time is up|time.s up)\b",
                text,
            )
            or occ != last_occ
            or not 0 <= t["start_ms"] - last_end <= 4000
            or previous is not None
            or (
                last_speaker == who
                and re.match(r"(?i)^(?:thank you,? )?(?:madam|mr\.?) chair[, .]", text)
                and last_end is not None
                and t["start_ms"] - last_end >= 1500
            )
        ):
            exchange += 1
        last_speaker = who
        exchanges[exchange].append(t)
        if (
            reset
            or (quoted and quoted.start() == 0)
            or occ != last_occ
            or (last_end is not None and not 0 <= t["start_ms"] - last_end <= 4000)
        ):
            previous = None
            chair = None
        last_occ = occ
        last_end = t["end_ms"]

        def emit(
            kind,
            value,
            target=None,
            polarity="support",
            turn=t,
            occurrence_id=occ,
            bill_id=bill,
            span=exchange,
        ):
            event = {
                "id": len(events) + 1,
                "type": kind,
                "exchange": span,
                "speaker": turn["speaker"],
                "target": target,
                "turn": turn["id"],
                "words": [turn["first_word"], turn["first_word"] + turn["word_count"]],
                "start_ms": turn["start_ms"],
                "end_ms": turn["end_ms"],
                "raw_ref": [source["normalized"], turn["id"]],
                "value": value,
                "occurrence": occurrence_id,
                "bill_id": bill_id,
                "rule": VERSION,
                "polarity": polarity,
                "conflicts": [],
            }
            events.append(event)
            return event

        if reset:
            emit("discontinuity", text, polarity="neutral")
            continue
        if quoted:
            text = text[: quoted.start()].rstrip()
            if not text:
                emit("mention", t["text"], polarity="neutral")
                continue
        if (
            previous
            and previous["speaker"] != who
            and who
            and re.match(
                r"(?i)^(?:(?:uh|um), )?(thank you|madam chair|mr\.? chair|mister chair|my name|I (move|am)|I'm)\b",
                text,
            )
        ):
            previous["target"] = who
            previous["response"] = t["id"]
            previous["response_exchange"] = exchange
            if re.match(r"(?i)^thank you,? (?:madam|mr\.?|mister) chair", text):
                chair = previous["speaker"]
                presiding = emit(
                    "presiding",
                    {"from": previous["start_ms"], "until": t["end_ms"]},
                    chair,
                    "neutral",
                )
                presiding["target_exchange"] = previous["exchange"]
        previous = None
        names = []
        for match in INTRO.finditer(text):
            name = person_name(match[1])
            if len(name.split()) >= 2 and not SPELL.fullmatch(name):
                names.append(name)
                emit("self", name)["offset"] = match.start(1)
        for match in [] if names else BARE.finditer(text):
            name = person_name(match[1])
            if (
                len(name.split()) >= 2
                and name not in names
                and not any(SPELL.fullmatch(w) for w in name.split())
                and not name.startswith(("That's ", "I'm ", "It's "))
            ):
                names.append(name)
                emit("self", name)["offset"] = match.start(1)
        for match in INTERLEAVED.finditer(text):
            name = match[1] + " " + match[2]
            if name not in names:
                names.append(name)
                emit("self", name)
        if re.search(
            r"(?i)\b(?:I (?:am |will )?(?:introduce|present|sponsor)(?:ing)?|opportunity to (?:introduce|present)) (?:this|the|house|senate|[hs]b)\b",
            text,
        ) and not re.search(r"(?i)\b(?:amendment|motion|substitute|guest)\b", text):
            emit("introducing_bill", True)
        spell = [m[0] for m in SPELL.finditer(text)]
        if spell:
            emit("spelling", spell)
        for match in DISTRICT.finditer(text):
            n = number(re.split("[ -]", match[2].lower()))
            if n and re.search(
                r"\b(?:represent(?:ing)?|from|my district)\b", text[: match.start()], re.IGNORECASE
            ):
                emit("district", [match[1][0].upper(), n])
        for match in ADDRESS.finditer(text):
            name = person_name(match[1])
            if not name:
                continue
            before = text[: match.start()].strip()
            after = text[match.end() :].strip(" .?!,")
            if not after and (
                not before
                or re.search(
                    r"(?i)\b(recognize|pleasure|call on|go ahead|next|thank you)[, .?]*$", before
                )
            ):
                previous = emit("recognition", name)
                previous["offset"] = match.start(1)
                title = match[0].split()[0].lower()
                previous["chamber"] = (
                    "S" if title.startswith("sen") else "H" if title.startswith("rep") else None
                )
            else:
                emit("address" if not before else "mention", name, polarity="neutral")["offset"] = (
                    match.start(1)
                )
        if re.search(r"(?i)\b(madam|mr\.?|mister) chair", text):
            emit("address", "chair", chair, "neutral")
        for ref in re.finditer(r"(House|Senate) Bill (\d+)", format_bills(text)):
            emit("bill_mention", [ref[1][0] + "B", int(ref[2])], polarity="neutral")
    add_claims(source, events, exchanges)
    bridge_procedural_interruptions(source, events, exchanges)
    return events, exchanges


def bridge_procedural_interruptions(source, events, exchanges):
    """Keep only short time checks and explicit spelling replies in an appearance."""
    starts = {e["exchange"] for e in events if e["type"] == "self"}
    blocks = {
        e["exchange"] for e in events if e["type"] in ("discontinuity", "recognition", "self")
    }
    by_span = defaultdict(list)
    for e in events:
        by_span[e["exchange"]].append(e)
    for n in sorted(starts):
        if n + 2 not in exchanges or n + 2 in blocks:
            continue
        before, warning, after = exchanges[n], exchanges[n + 1], exchanges[n + 2]
        if (
            len(warning) != 1
            or not before[0]["speaker"]
            or before[0]["speaker"] != after[0]["speaker"]
            or warning[0]["speaker"] == before[0]["speaker"]
            or any(
                occurrence(source, row)[0] != occurrence(source, before[-1])[0]
                for row in (warning[0], after[0])
            )
        ):
            continue
        message = warning[0]["text"].strip()
        elapsed = after[0]["start_ms"] - before[-1]["end_ms"]
        timer = re.fullmatch(r"(?i)(?:one|1) minute(?: remaining| left)?[.!]?", message)
        reply = next(
            (e for e in by_span[n + 2] if e["type"] == "spelling" and e["turn"] == after[0]["id"]),
            None,
        )
        if timer and 0 <= elapsed <= 4000:
            if re.match(
                r"(?i)^(?:thank you,? )?(?:madam chair|mr\.? chair|good morning)", after[0]["text"]
            ):
                continue
        elif (
            reply
            and 0 <= elapsed <= 10000
            and re.search(r"(?i)\bspell your (?:last )?name\b", message)
        ):
            reply["requested_by"] = warning[0]["id"]
        else:
            continue
        before.extend(exchanges.pop(n + 2))
        for e in by_span[n + 2]:
            e["exchange"] = n


def extract(source):
    return extract_exchanges(source)[0]


def add_claims(source, events, exchanges):
    by_turn = defaultdict(list)
    for e in events:
        by_turn[e["turn"]].append(e)
    for span, turns in exchanges.items():
        # Join adjacent introduction fragments only. Never borrow a later speaker's role.
        i = 0
        while i < len(turns):
            t = turns[i]
            names = [e["value"] for e in by_turn[t["id"]] if e["type"] == "self"]
            rows = [t]
            if names:
                for following in turns[i + 1 : i + 3]:
                    if following["start_ms"] - t["start_ms"] > 24000 or any(
                        e["type"] in ("self", "discontinuity", "recognition")
                        for e in by_turn[following["id"]]
                    ):
                        break
                    rows.append(following)
            i += len(rows)
            if RESET.search(t["text"]):
                continue
            text = " ".join(r["text"] for r in rows)
            spelling = [
                w
                for r in rows
                for e in by_turn[r["id"]]
                if e["type"] == "spelling"
                for w in e["value"]
            ]
            occ, bill = occurrence(source, t)
            last = rows[-1]
            for claim in claims(text):
                if not (names or claim["capacity"] or claim["stance"] != "unknown"):
                    continue
                claim.update(name=names[0] if len(names) == 1 else None, spelling=spelling)
                events.append(
                    {
                        "id": len(events) + 1,
                        "type": "testimony",
                        "exchange": span,
                        "speaker": t["speaker"],
                        "target": None,
                        "turn": t["id"],
                        "end_turn": last["id"],
                        "words": [t["first_word"], last["first_word"] + last["word_count"]],
                        "start_ms": t["start_ms"],
                        "end_ms": last["end_ms"],
                        "raw_ref": [source["normalized"], t["id"], last["id"]],
                        "value": claim,
                        "occurrence": occ,
                        "bill_id": bill if occurrence(source, last) == (occ, bill) else None,
                        "rule": VERSION,
                        "polarity": "neutral",
                        "conflicts": [],
                    }
                )


def rank(evidence, people, bills, level):
    candidates = []
    selfs = [e for e in evidence if e["type"] == "self"]
    districts = [e for e in evidence if e["type"] == "district"]
    presiding = [e for e in evidence if e["type"] == "presiding"]
    recognized = [e for e in evidence if e["type"] == "recognition"]
    for key, p in people.items():
        names = {norm(n) for n in [p["name"], *p["aliases"]]}
        exact = [e for e in selfs if norm(e["value"]) in names]
        fuzzy = [e for e in selfs if any(similar(norm(e["value"]), n) for n in names)]
        rec = [
            e
            for e in recognized
            if norm(e["value"]) in (norm(p["name"]), norm(p["name"].split()[-1]))
        ]
        approximate = [
            e
            for e in recognized
            if e not in rec
            and e.get("chamber")
            and p["kind"] == "legislator"
            and similar(
                norm(e["value"]),
                norm(p["name"].split()[-1] if len(e["value"].split()) == 1 else p["name"]),
            )
        ]
        chair = (
            level >= 3 and presiding and p["member"] and set(p["roles"]).intersection({"CH", "VC"})
        )
        if not (exact or fuzzy or (level >= 3 and (rec or approximate)) or chair):
            continue
        features = {}
        support = []
        contrary = []
        if exact or fuzzy:
            features["self" if exact else "fuzzy"] = 5 if exact else 1
            support += exact or fuzzy
        if level >= 1 and p.get("number") and p.get("chamber"):
            for e in districts:
                if e["value"] == [p["chamber"], p["number"]]:
                    features["district"] = 2 if p["observed"] else 4
                    support.append(e)
                else:
                    contrary.append(e)
        if level >= 2 and p["member"]:
            features["committee"] = 1
        if level >= 3:
            if approximate:
                features["similar_address"] = 1
                support += approximate
            if chair:
                features["possible_presider"] = 2 if "CH" in p["roles"] else 1
                support += presiding
            if rec:
                features["recognition"] = 3
                support += rec
                contrary.extend(
                    e
                    for e in rec
                    if p["chamber"] and e.get("chamber") and e["chamber"] != p["chamber"]
                )
            if p["kind"] == "legislator":
                for e in evidence:
                    b = bills.get(e["bill_id"])
                    if (
                        b
                        and b["number"] is not None
                        and e["type"] == "bill_mention"
                        and e["value"] != [b["type"], b["number"]]
                    ):
                        contrary.append(e)
                    if b and p["id"] in (
                        b["sponsor_id"],
                        b["carrier_id"],
                        *(b["cosponsor_ids"] or []),
                    ):
                        features["bill"] = 1
                        support.append(e)
        # Independent presenter statement and unique district identify a sponsor.
        # A sound-alike name is only a consistency check, never sufficient on its own.
        presenting = [
            e
            for e in evidence
            if e["type"] == "introducing_bill"
            and bills.get(e["bill_id"], {}).get("sponsor_id") == p["id"]
        ]
        if level >= 3 and presenting and "district" in features and p["kind"] == "legislator":
            features["presenter"] = 3
            support += presenting
        strong = bool(
            (exact and ("district" in features or "recognition" in features))
            or (fuzzy and "presenter" in features and not p["competing_seat"])
        )
        candidates.append(
            {
                "identity": key,
                "features": features,
                "score": sum(features.values()),
                "competing_seat": p["competing_seat"],
                "strong": strong,
                "support": sorted({e["id"] for e in support}),
                "contrary": sorted({e["id"] for e in contrary}),
            }
        )
    return sorted(candidates, key=lambda c: (-c["score"], c["identity"]))


def spelling_leads(source, events, people):
    """Private, review-only substitutions on explicit names, never on speaker labels."""
    for event in events:
        if "offset" not in event:
            continue
        original = event["value"]
        start = event["offset"]
        text = source["turns"][event["turn"] - 1]["text"]
        if text[start : start + len(original)] != original:
            continue
        full = event["type"] == "self" or len(original.split()) > 1
        key = norm(original)
        if len(key) < 5:
            continue
        options: dict[str, str] = {}
        for identity, p in people.items():
            if p["kind"] != "legislator":
                continue
            candidate = p["name"] if full else p["name"].split()[-1]
            if candidate == original:
                options.clear()
                break
            if similar(key, norm(candidate)):
                options[identity] = candidate
        if options:
            event["spellings"] = options


def infer(source, pair=None, stale=None, prior=None):
    people, bills, hints = context(source, pair, stale or {"roster": False, "bills": False})
    events, exchanges = extract_exchanges(source)
    spelling_leads(source, events, people)
    by_exchange = defaultdict(list)
    mixed = set()
    witnesses = {}
    for e in events:
        if e["type"] in ("recognition", "presiding"):
            if e["target"]:
                by_exchange[e.get("response_exchange") or e["target_exchange"]].append(e)
        elif e["type"] in ("self", "district", "spelling", "bill_mention", "introducing_bill"):
            by_exchange[e["exchange"]].append(e)
    old = {g["turns"][0]: g for g in prior["groups"]} if prior else {}
    groups = []
    for span, turns in exchanges.items():
        first = turns[0]["id"]
        speaker = turns[0]["speaker"]
        facts = by_exchange[span]
        names = [e for e in facts if e["type"] == "self"]
        conflicts = len({norm(e["value"]) for e in names}) > 1
        if conflicts:
            for e in names:
                e["conflicts"] = [f["id"] for f in names if norm(e["value"]) != norm(f["value"])]
                if any(f["turn"] == e["turn"] and f["id"] in e["conflicts"] for f in names):
                    mixed.add(e["turn"])
        # Only people retrievable from these facts can affect this ranking.
        keys = [norm(e["value"]) for e in facts if e["type"] in ("self", "recognition")]
        pool = {
            key: p
            for key, p in people.items()
            if (
                any(e["type"] == "presiding" for e in facts)
                and p["member"]
                and set(p["roles"]).intersection({"CH", "VC"})
            )
            or any(
                similar(k, norm(p["name"].split()[-1]))
                or any(similar(k, norm(n)) for n in [p["name"], *p["aliases"]])
                for k in keys
            )
        }
        dependency = fingerprint(
            [
                VERSION,
                span,
                source["revision"],
                source["asset"],
                turns,
                facts,
                pool,
                [bills.get(e["bill_id"]) for e in facts],
            ]
        )
        if old.get(first, {}).get("dependency") == dependency:
            g = old[first]
            groups.append(g)
            for v in g["variants"].values():
                for c in v["alternatives"]:
                    key = c["identity"]
                    if key.startswith("witness:"):
                        witnesses[key] = prior["people"][key]
            continue
        candidates = {}
        for stage, level in enumerate(LEVELS):
            choices = rank(facts, pool, bills, stage)
            if (
                names
                and not conflicts
                and speaker is not None
                and not any("self" in c["features"] for c in choices)
            ):
                spell = [
                    e
                    for e in facts
                    if e["type"] == "spelling"
                    and (e.get("requested_by") or abs(e["turn"] - names[0]["turn"]) <= 2)
                ]
                value = names[0]["value"]
                spelled = [norm(part) for e in spell for part in e["value"]]
                strong = (norm(value) in spelled or norm(value.split()[-1]) in spelled) and all(
                    part in [norm(value), *map(norm, value.split())] for part in spelled
                )
                key = (
                    "witness:"
                    + fingerprint([source["revision"], source["asset"], names[0]["id"]])[:24]
                )
                witnesses[key] = {"kind": "witness", "name": value, "eligible": False}
                if strong or not choices:
                    choices.append(
                        {
                            "identity": key,
                            "features": {"self": 5, "spelling": int(strong) * 3},
                            "strong": strong,
                            "score": 5 + int(strong) * 3,
                            "support": [names[0]["id"], *[e["id"] for e in spell]],
                            "contrary": [],
                        }
                    )
                    choices.sort(key=lambda c: (-c["score"], c["identity"]))
            top = choices[0] if choices else None
            ambiguous = conflicts or bool(
                top
                and (
                    top.get("competing_seat")
                    or top["contrary"]
                    or (
                        len(choices) > 1
                        and top["score"] - choices[1]["score"] <= 1
                        or (
                            len(choices) > 1
                            and top["strong"]
                            and choices[1]["strong"]
                            and not choices[1]["contrary"]
                        )
                    )
                )
            )
            status = (
                "ambiguous"
                if ambiguous
                else "proposed"
                if speaker and top and top["strong"]
                else "unknown"
            )
            candidates[level] = {
                "status": status,
                "identity": top["identity"] if top and status == "proposed" else None,
                "alternatives": choices,
                "reason": "conflicting introductions"
                if conflicts
                else "competing or contrary evidence"
                if ambiguous
                else "presenter and district match the sponsor"
                if status == "proposed" and top and "presenter" in top["features"]
                else "corroborated introduction"
                if status == "proposed"
                else "insufficient independent evidence",
            }
        groups.append(
            {
                "exchange": span,
                "dependency": dependency,
                "speaker": speaker,
                "turns": [t["id"] for t in turns],
                "duration_ms": sum(t["end_ms"] - t["start_ms"] for t in turns),
                "conflict": conflicts,
                "events": [e["id"] for e in facts],
                "variants": candidates,
            }
        )
    return {
        "groups": groups,
        "events": events,
        "people": people | witnesses,
        "mixed": sorted(mixed),
        "hints": hints,
    }
