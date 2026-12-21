import asyncio
import json
import shutil
from types import SimpleNamespace

import pytest

from meeting_media.audio import assemble, choices, collect, command, extract, parse_media, validate
from meeting_media.captions import Segment
from meeting_media.ingest import Missing
from meeting_media.targets import TARGETS, resolve

BASE = "https://streaming-content.legmt.gov/pmc/test/"
MASTER = b"""#EXTM3U
#EXT-X-MEDIA:TYPE=AUDIO,LANGUAGE="en",URI="wrong",GROUP-ID="z"
#EXT-X-MEDIA:TYPE=AUDIO,LANGUAGE="eng",URI="en",GROUP-ID="a"
#EXT-X-STREAM-INF:BANDWIDTH=300,AUDIO="a"
high
#EXT-X-STREAM-INF:BANDWIDTH=200
low
#EXT-X-STREAM-INF:BANDWIDTH=100,CODECS="mp4a.40.2"
plain
"""
MEDIA = b"#EXTM3U\n#EXTINF:1,\none?sig=secret\n#EXTINF:1,\ntwo\n#EXT-X-ENDLIST\n"


def test_select():
    assert [url for _, url in choices(MASTER, BASE)] == [
        BASE + i for i in ["en", "plain", "low", "high"]
    ]
    assert choices(MEDIA, BASE)[0][0] == "direct"
    assert TARGETS["judiciary"].folder.parts[2] == "historical"
    assert TARGETS["government"].folder.parts[2] == "interim"


@pytest.mark.parametrize(
    "bad",
    [b"#EXT-X-GAP", b"#EXT-X-DISCONTINUITY", b"#EXT-X-KEY:METHOD=AES-128", b"#EXT-X-BYTERANGE:100"],
)
def test_limits(bad):
    with pytest.raises((Missing, ValueError)):
        parse_media(MEDIA.replace(b"\ntwo", b"\n" + bad + b"\ntwo"), BASE)
    with pytest.raises(Missing):
        parse_media(MEDIA.split(b"#EXT-X-ENDLIST")[0], BASE)


@pytest.mark.parametrize("fault", ["title", "asset", "committee", "live"])
def test_revalidate(fault):
    t = TARGETS["judiciary"]

    async def request(url, body):
        if "committees" in url:
            entry = {
                "id": 97,
                "meetingTime": t.day + "T08:00",
                "standingCommittee": {
                    "sessionId": 2,
                    "committeeDetails": {
                        "committeeCode": {"code": "bad" if fault == "committee" else t.code}
                    },
                },
            }
        elif body:
            entry = {"standingCommitteeMeetingId": 97, "nomadAssetUuid": t.asset}
        else:
            return json.dumps(
                {
                    "itemId": t.item,
                    "title": "Sound Test" if fault == "title" else "House Judiciary",
                    "video": {
                        "assetId": "TBD" if fault == "asset" else t.asset,
                        "fullHlsUrl": BASE,
                        "liveOutputStatus": int(fault == "live"),
                    },
                }
            )
        return json.dumps({"content": [entry], "last": True})

    with pytest.raises(Missing):
        asyncio.run(resolve(t, None, request))


def test_resume_and_changed(tmp_path, monkeypatch):
    calls = []

    def fake(raw, init, s):
        from meeting_media.store import digest

        if raw == b"bad":
            raise Missing("corrupt")
        return raw, {"hash": digest(raw)}

    monkeypatch.setattr("meeting_media.audio.extract", fake)

    async def get(url):
        calls.append(url)
        if url == BASE:
            return MASTER
        if url == BASE + "en":
            return MEDIA + b"\n" if changed and calls.count(url) >= 2 else MEDIA
        if "two" in url and calls.count(url) == 1:
            return b"bad"
        return b"good"

    t = SimpleNamespace(duration=2, folder=tmp_path)
    changed = False
    with pytest.raises(Missing, match="segment 1"):
        asyncio.run(collect(t, BASE, get, print))
    _, cache, entries, _ = asyncio.run(collect(t, BASE, get, print))
    assert len(entries) == 2 and all(b"secret" not in f.read_bytes() for f in cache.iterdir())
    changed = True
    calls.clear()
    with pytest.raises(Missing, match="changed"):
        asyncio.run(collect(t, BASE, get, print))
    assert BASE + "two" not in calls


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="install FFmpeg")
@pytest.mark.parametrize("muxed", [True, False])
def test_real_media(tmp_path, muxed):
    args = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=500:sample_rate=48000"]
    if muxed:
        args += ["-f", "lavfi", "-i", "color=size=64x64:rate=25", "-c:v", "mpeg2video"]
    raw = command([*args, "-t", "2", "-c:a", "aac", "-f", "mpegts", "pipe:1"])
    data, entry = extract(raw, b"", Segment(0, 0, BASE, 0, 2000, None))
    (tmp_path / "0.audio").write_bytes(data)
    path, config, duration = assemble(
        tmp_path, tmp_path, [entry | {"sequence": 0, "start_ms": 0, "end_ms": 2000}], b""
    )
    assert config["codec_name"] == "aac" and abs(duration - 2000) < 100
    with pytest.raises(Missing):
        validate(path, 3000)
