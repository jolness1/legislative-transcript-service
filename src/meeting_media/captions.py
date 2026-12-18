"""WebVTT and the standalone WebVTT segment profile used by Montana HLS."""

import re
from dataclasses import dataclass
from decimal import Decimal
from urllib.parse import urljoin

WRAP = 1 << 33
CLOCK = re.compile(r"(?:(\d{2,}):)?([0-5]\d):([0-5]\d)\.(\d{3})")


def millis(value):
    match = CLOCK.fullmatch(value)
    if not match:
        raise ValueError("invalid cue timestamp")
    h, m, s, ms = map(int, match.groups("0"))
    return ((h * 60 + m) * 60 + s) * 1000 + ms


def stamp(ms):
    seconds, ms = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{ms:03}"


def render(cues):
    return "WEBVTT\n\n" + "".join(
        f"{c.cue_id}\n{stamp(c.start_ms)} --> {stamp(c.end_ms)}\n{c.text}\n\n" for c in cues
    )


@dataclass(frozen=True)
class Line:
    index: int
    start: int
    end: int
    text: str
    identifier: str
    settings: str


def parse_vtt(raw):
    text = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n(?:[ \t]*\n)+", text.strip("\n"))
    header = blocks[0].splitlines()
    if not header or not re.fullmatch(r"WEBVTT(?:[ \t].*)?", header[0]) or "-->" in blocks[0]:
        raise ValueError("invalid WebVTT header")
    mapping = None
    for line in header[1:]:
        if line.startswith("X-TIMESTAMP-MAP"):
            fields = dict(
                field.strip().split(":", 1) for field in line.partition("=")[2].split(",")
            )
            if set(fields) != {"MPEGTS", "LOCAL"} or mapping is not None:
                raise ValueError("invalid timestamp map")
            mapping = (int(fields["MPEGTS"]), millis(fields["LOCAL"]))
    cues = []
    errors = []
    for index, block in enumerate(blocks[1:]):
        lines = block.split("\n")
        if re.fullmatch(r"NOTE(?:[ \t].*)?|STYLE|REGION", lines[0]):
            continue
        identifier = lines.pop(0) if "-->" not in lines[0] else ""
        try:
            start, arrow, end, *settings = lines.pop(0).split()
            a, b = millis(start), millis(end)
            if arrow != "-->" or b <= a or not lines or any("-->" in t for t in lines):
                raise ValueError
            cues.append(Line(index, a, b, "\n".join(lines), identifier, " ".join(settings)))
        except (ValueError, IndexError):
            errors.append(index)
    return mapping, cues, errors


def lines_of(raw):
    lines = raw.decode("utf-8-sig").splitlines()
    if not lines or lines[0].strip() != "#EXTM3U":
        raise ValueError("invalid HLS header")
    return [line.strip() for line in lines[1:] if line.strip()]


def english_track(raw, url):
    for line in lines_of(raw):
        if line.startswith("#EXT-X-MEDIA:"):
            attrs = {k: v.strip('"') for k, v in re.findall(r'([A-Z-]+)=("[^"]*"|[^,]+)', line)}
            if (
                attrs.get("TYPE") == "SUBTITLES"
                and attrs.get("LANGUAGE", "").lower().split("-")[0] == "en"
                and attrs.get("URI")
            ):
                return urljoin(url, attrs["URI"])
    raise ValueError("no English subtitles")


@dataclass(frozen=True)
class Segment:
    sequence: int
    epoch: int
    url: str
    start: int
    end: int
    pdt: str | None
    gap: bool = False


def playlist(raw, url):
    result: list[Segment] = []
    seq = epoch = 0
    at = Decimal(0)
    duration = pdt = None
    gap = ended = False
    for line in lines_of(raw):
        tag, _, value = line.partition(":")
        if tag == "#EXT-X-MEDIA-SEQUENCE":
            seq = int(value)
        elif tag == "#EXT-X-DISCONTINUITY-SEQUENCE":
            epoch = int(value)
        elif tag == "#EXT-X-DISCONTINUITY":
            epoch += 1
        elif tag == "#EXT-X-PROGRAM-DATE-TIME":
            pdt = value
        elif tag == "#EXT-X-ENDLIST":
            ended = True
        elif tag == "#EXT-X-GAP":
            gap = True
        elif tag in ("#EXT-X-MAP", "#EXT-X-BYTERANGE", "#EXT-X-KEY", "#EXT-X-SKIP"):
            raise ValueError("unsupported playlist feature")
        elif tag == "#EXTINF":
            token = value.split(",")[0]
            if duration is not None or not re.fullmatch(r"\d{1,6}(?:\.\d+)?", token):
                raise ValueError("invalid duration")
            duration = Decimal(token) * 1000
        elif not line.startswith("#"):
            if ended or not duration or len(result) >= 20000 or min(seq, epoch) < 0:
                raise ValueError("invalid segment")
            result.append(
                Segment(seq, epoch, urljoin(url, line), round(at), round(at + duration), pdt, gap)
            )
            at += duration
            seq += 1
            duration = pdt = None
            gap = False
    if not result or duration is not None:
        raise ValueError("empty or truncated playlist")
    return result, ended


def unwrap(pts, expected):
    """Nearest 33-bit presentation timestamp to an epoch-local prediction."""
    return pts + ((expected - pts + WRAP // 2) // WRAP) * WRAP
