"""First-person testimony claims. No persistent affiliation or lobbying inference."""

import re

# Capture the words of a named organization, stopping before a new clause.
ORG = r"(?P<organization>(?:(?:the|The) )?[A-Z][\w’'&-]*(?: (?:[A-Z][\w’'&-]*|(?:and|for|of|the|to|&)(?= (?:[A-Z]|the ))))*)"
ROLE = re.compile(
    r"(?i:\bI(?:'m|’m| am| serve as| work as) (?:also )?(?:(?:the|a|an) )?)"
    r"(?P<role>(?i:(?:(?:chief|executive|legal|policy|general|senior|assistant|deputy) )*"
    r"(?:counsel(?: and director of government affairs)?|director|president|attorney|ambassador|secretary|chair|coordinator|manager|member|officer|founder|representative)))"
    r"(?i: (?:of|with|for|at) (?:a small organization called )?)" + ORG
)
REPRESENT = re.compile(
    r"(?i:\b(?:I (?:currently )?represent|I(?:'m|’m| am) (?:here )?representing|I speak for|"
    r"(?:I(?:'m|’m| am| rise| stand| testify| speak)|also here) (?:here )?(?:today )?(?:speaking )?on behalf of)"
    r" (?:my client, )?)" + ORG
)
INTRO_PARTY = re.compile(
    r"(?i:(?<!am )(?<!m )(?<!also )\bhere (?:today )?(?:on behalf of|representing) )" + ORG
)
PERSONAL = re.compile(
    r"\b(?:I (?:am )?represent(?:ing)? myself|I(?:'m|’m| am) (?:here )?representing myself|in my personal capacity|on my own behalf)\b",
    re.IGNORECASE,
)
POSITION = re.compile(
    r"\b(?:I(?:'m|’m| am)?|we(?: are)?)\s+(?:here\s+)?(?:today\s+)?"
    r"(?:in |to |stand in |rise in |testify in |strongly |urge a |urging a )?"
    r"(support|oppose|opposition|informational|an informational witness|yes vote|no vote)\b",
    re.IGNORECASE,
)
NEGATED = re.compile(
    r"\b(?:not|never|don't|don’t|doesn't|doesn’t|opponents|proponents|against us)\b", re.IGNORECASE
)
QUOTED = re.compile(
    r'["“]|\b(?:quote|quoted|says?|said|reads?|wrote|on behalf of the chair)\b', re.IGNORECASE
)


def claims(text):
    """Return each role or represented party independently, even within one introduction."""
    text = QUOTED.split(text, 1)[0]
    affiliations: list[tuple[str | None, str | None, str | None]] = []
    patterns = [(ROLE, "role"), (REPRESENT, "organization")]
    if re.search(r"(?i)\b(?:my name is|I am|I'm|I’m|for the record)\b", text):
        patterns.append((INTRO_PARTY, "organization"))
    for pattern, capacity in patterns:
        for m in pattern.finditer(text):
            org = m["organization"]
            if re.match(
                r"(?i)^(?:the )?(?:house|senate|district|HD|SD|I|My|Montana House|Montana Senate)\b",
                org,
            ):
                continue
            # A negated or past role is not a current assertion.
            if re.search(
                r"(?i)\b(?:not|never|formerly|no longer)\b",
                text[max(0, m.start() - 22) : m.start()],
            ):
                continue
            affiliations.append((capacity, org, m.groupdict().get("role")))
    affiliations = list(dict.fromkeys(affiliations))
    if PERSONAL.search(text):
        affiliations.append(("personal", None, None))
    positions = set()
    for sentence in re.split(r"[.!?]+\s*", text):
        if NEGATED.search(sentence):
            continue
        for match in POSITION.finditer(sentence):
            word = match[1].lower()
            positions.add(
                "support"
                if word in ("support", "yes vote")
                else "opposition"
                if word.startswith(("opp", "no vote"))
                else "informational"
            )
        if affiliations:
            if re.search(
                r"\bhere to express (?:our|my) (?:strong )?support\b", sentence, re.IGNORECASE
            ):
                positions.add("support")
            if re.search(
                r"\b(?:I|we|my client|on behalf of)\b.*\bin (?:respectful |strong )?opposition to\b",
                sentence,
                re.IGNORECASE,
            ):
                positions.add("opposition")
    stance = "unknown"
    if positions:
        stance = (
            "mixed"
            if len(positions) > 1
            else "conditional"
            if re.search(r"\b(if|unless|provided|conditional)\b", text, re.IGNORECASE)
            else positions.pop()
        )
    amendment = re.search(r"\bamendments?\b", text, re.IGNORECASE)
    bill = re.search(r"\bbill\b|\b[hs]b\b", text, re.IGNORECASE)
    scope = (
        "unknown"
        if amendment and bill
        else "amendment"
        if amendment
        else "bill"
        if bill
        else "unknown"
    )
    result = []
    if not affiliations:
        affiliations.append((None, None, None))
    for capacity_value, org_value, role in affiliations:
        claim = {
            "capacity": capacity_value,
            "organization": org_value,
            "stance": "unknown"
            if len(affiliations) > 1 and capacity_value != "personal"
            else stance,
            "scope": scope,
        }
        if role:
            claim["role"] = role
        result.append(claim)
    return result
