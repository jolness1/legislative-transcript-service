"""Conservative formatting for private reading copies. Never used for scoring."""

import re

SMALL = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
TENS = ["twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
NUMBERS = (
    {word: i for i, word in enumerate(SMALL)}
    | {word: i * 10 for i, word in enumerate(TENS, 2)}
    | {"oh": 0}
)
WORD = r"(?:" + "|".join([*NUMBERS, "hundred", "thousand", r"\d+"]) + r")\b"
SEP = r"[ \t\-‑‐]+"
BILL = re.compile(
    r"\b(house bill|senate bill|hb|sb)\s+("
    + WORD
    + r"(?:"
    + SEP
    + r"(?:(?<=hundred )and )?"
    + WORD
    + r")*)",
    re.IGNORECASE,
)


def under_hundred(words):
    if len(words) == 1:
        return NUMBERS.get(words[0])
    if len(words) == 2 and words[0] in TENS and words[1] in SMALL[1:10]:
        return NUMBERS[words[0]] + NUMBERS[words[1]]
    return None


def number(words):
    if len(words) == 1 and words[0].isdigit():
        return int(words[0]) if len(words[0]) <= 4 else None
    if words[0] in SMALL[1:10]:
        first = NUMBERS[words[0]]
        if words[1:2] == ["thousand"]:
            tail = words[2:]
            n = number(tail) if tail and "thousand" not in tail else None
            if not tail or (n and n < 1000):
                return first * 1000 + (n or 0)
            return None
        if words[1:2] == ["hundred"]:
            tail = words[2:]
            if tail[:1] == ["and"]:
                tail = tail[1:]
            n = under_hundred(tail)
            return first * 100 + (n or 0) if not tail or n else None
        if len(words) <= 4 and all(w in [*SMALL[:10], "oh"] for w in words):
            return int("".join(str(NUMBERS[w]) for w in words))
        tail_value = under_hundred(words[1:])
        if tail_value and tail_value >= 10:
            return first * 100 + tail_value
    return under_hundred(words)


def format_bills(text):
    def display(match):
        n = number(re.split(SEP, match[2].lower()))
        if not n or n > 9999:
            return match[0]
        chamber = "House" if match[1][0].lower() == "h" else "Senate"
        return f"{chamber} Bill {n}"

    return BILL.sub(display, text)
