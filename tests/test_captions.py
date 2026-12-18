import asyncio
import json

import httpx
import pytest

from meeting_media.captions import WRAP, parse_vtt, playlist
from meeting_media.ingest import Download, Missing, checked, ingest

BASE = "https://streaming-content.legmt.gov/pmc/example/"
MASTER = BASE + "master.m3u8"
TRACK = BASE + "sub/list.m3u8"
ASSET = "3c29ac5e-2a84-4ee9-bfca-e3aac7df1836"
ITEM = {"title": "Example", "video": {"assetId": ASSET, "fullHlsUrl": MASTER}}
EMPTY = b"WEBVTT\n\n"
SAMPLE = b"WEBVTT\n\n00:01.000 --> 00:02.123\nText\n"
MASTER_DATA = b"""#EXTM3U
#EXT-X-MEDIA:TYPE=SUBTITLES,LANGUAGE="fr",URI="fr.m3u8"
#EXT-X-MEDIA:TYPE=SUBTITLES,NAME="English",LANGUAGE="en-US",URI="sub/list.m3u8"
#EXT-X-STREAM-INF:BANDWIDTH=2500000
video.m3u8
"""
TRACK_DATA = b"""#EXTM3U
#EXT-X-MEDIA-SEQUENCE:12
#EXT-X-PROGRAM-DATE-TIME:2026-12-15T10:00:00Z
#EXTINF:10.000,
1.vtt
#EXTINF:10.000,
2.vtt
#EXT-X-DISCONTINUITY
#EXTINF:9.987,
3.vtt
#EXT-X-ENDLIST
"""


def vtt(pts, start, end, local="00:00.000"):
    return (
        f"WEBVTT\nX-TIMESTAMP-MAP=LOCAL:{local},MPEGTS:{pts}\n\n{start} --> {end}\nText\n".encode()
    )


def test_segmented(tmp_path):
    bodies = {
        MASTER: MASTER_DATA,
        TRACK: TRACK_DATA,
        BASE + "sub/1.vtt": vtt(WRAP - 450000, "00:09.000", "00:12.000"),
        BASE + "sub/2.vtt": vtt(450000, "00:01.000", "00:04.000", "00:02.000"),
    }
    calls = []

    async def fetch(url):
        calls.append(url)
        if url not in bodies:
            raise Missing("not captured")
        return bodies[url]

    first = asyncio.run(ingest(ITEM, fetch, tmp_path))
    assert first.coverage.caption_status == "partial"
    assert first.coverage.failed_segments == 1
    assert first.coverage.gaps[0].start_ms == 20000
    assert len(first.cues) == 1
    assert first.cues[0].start_ms == 9000 and first.cues[0].end_ms == 12000
    assert [ref.segment_sequence for ref in first.cues[0].source_refs] == [12, 13]
    bodies[BASE + "sub/3.vtt"] = vtt(990000, "00:01.000", "00:02.000")
    second = asyncio.run(ingest(ITEM, fetch, tmp_path))
    assert second.coverage.caption_status == "complete"
    assert second.timeline_status == "uncertain"
    assert second.duration_ms == 29987 and second.cues[-1].start_ms == 21000
    assert second.cues[0].cue_id == first.cues[0].cue_id
    assert second == asyncio.run(ingest(ITEM, fetch, tmp_path))
    assert calls.count(BASE + "sub/1.vtt") == 1
    assert calls.count(BASE + "sub/3.vtt") == 2
    assert not any("video" in url for url in calls)
    dest = tmp_path / "recordings" / ASSET / "revisions" / second.revision
    assert json.loads((dest / "files.json").read_text())[1]["unwrapped_pts"] == WRAP + 450000
    assert len(parse_vtt((dest / "transcript.vtt").read_bytes())[1]) == 2


@pytest.mark.parametrize("mode", ["rolling", "changed", "malformed", "empty"])
def test_completeness(tmp_path, mode):
    playlists = 0

    async def fetch(url):
        nonlocal playlists
        if url == MASTER:
            return MASTER_DATA
        if url == TRACK:
            playlists += 1
            if mode == "rolling" or (mode == "changed" and playlists == 2):
                return TRACK_DATA.split(b"#EXT-X-ENDLIST")[0]
            return TRACK_DATA
        return b"WEBVTT\n\nbroken\n" if mode == "malformed" else EMPTY

    result = asyncio.run(ingest(ITEM, fetch, tmp_path))
    assert result.coverage.downloaded_segments == 3
    assert result.coverage.caption_status == {"empty": "complete", "malformed": "failed"}.get(
        mode, "partial"
    )
    assert not result.cues


def test_standalone(tmp_path):
    url = "https://streaming-content.legmt.gov/mc/asset/example.vtt?sig=private"

    async def fetch(request):
        assert request == url
        return SAMPLE

    item = ITEM | {"duration": 3, "subtitles": [{"language": "en", "fullUrl": url}]}
    result = asyncio.run(ingest(item, fetch, tmp_path))
    assert result.cues[0].end_ms == 2123
    assert result.cues[0].source_refs[0].segment_sequence is None
    assert all(
        b"private" not in path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()
    )


def test_format():
    raw = "\ufeffWEBVTT\r\n\r\nNOTE example\r\n\r\nSTYLE\ncolor\n\ncue 1\n00:00.012 --> 01:00.000 align:start\n<i>Hé</i>\nthere\n\ninvalid"
    _, cues, errors = parse_vtt(raw.encode())
    assert errors and len(cues) == 1
    assert cues[0].identifier == "cue 1" and cues[0].settings == "align:start"
    assert cues[0].text == "<i>Hé</i>\nthere"
    for bad in (b"", b"WEBVTT\n\n\xff", b"HTML"):
        with pytest.raises(ValueError):
            parse_vtt(bad)
    with pytest.raises(ValueError):
        playlist(b"#EXTM3U\n#EXTINF:5,\n", TRACK)


def test_http():
    for url in ["http://localhost/pmc/a", "https://127.0.0.1/pmc/a", BASE + "../secret"]:
        with pytest.raises(Missing):
            checked(url)

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda r: httpx.Response(403))
        ) as http:
            with pytest.raises(Missing, match="403"):
                await Download(http)(MASTER + "?sig=private")

    asyncio.run(check())


def test_observed_rollover():
    # General Government, 2026-12-15, caption sequences 624 and 625.
    from meeting_media.captions import unwrap

    assert unwrap(553528, 8589588120) - 8589588120 == 900000


def test_probe_and_verify(tmp_path, monkeypatch):
    from meeting_media.montana import observe_item, record
    from meeting_media.probe import probe
    from meeting_media.store import connect
    from meeting_media.verify import verify

    item = ITEM | {"itemId": "1989416d-c9c5-40dd-acc7-845a41708808"}
    db = connect(tmp_path)
    with db:
        target, state = observe_item(db, item, "2026-12-15")
        record(
            db,
            tmp_path,
            "2026-12-15",
            "GET",
            "https://example.com",
            None,
            200,
            item,
            "ok",
            target,
            state,
        )
    db.close()

    async def fetch(url):
        if url == MASTER:
            return MASTER_DATA
        if url == TRACK:
            return TRACK_DATA
        if url == BASE + "video.m3u8":
            return TRACK_DATA.replace(b".vtt", b".ts")
        if url.endswith(".ts"):
            return b"synthetic"
        seq = int(url.split("/")[-1][0])
        return vtt(900000 * seq, "00:00.001", "00:01.000").replace(
            b"Text", b"Example sentence used for testing."
        )

    monkeypatch.setattr("meeting_media.probe.first_video_pts", lambda raw: 900000)
    t = asyncio.run(ingest(item, fetch, tmp_path))
    assert verify(tmp_path, ASSET, t.revision) == t
    points = asyncio.run(probe(tmp_path, ASSET, t.revision, fetch))
    assert points[0]["delta_ticks"] == 0
    assert points[-1]["delta_ticks"] == -1800000
    assert points[0]["cue_id"] == t.cues[0].cue_id
    from meeting_media.listening import worksheet

    sheet = worksheet(tmp_path).read_text()
    assert sheet.count("<tr data-id=") == 3
    assert "timeCode=00:00:00" in sheet
    assert t.cues[-1].cue_id in sheet
    path = tmp_path / "blobs" / t.cues[0].source_refs[0].blob_sha256
    path.write_bytes(b"damaged")
    with pytest.raises(ValueError, match="damaged"):
        verify(tmp_path, ASSET, t.revision)


def test_replay_cache_repair_and_bounded_downloads(tmp_path):
    from meeting_media.verify import verify

    track = (
        b"#EXTM3U\n"
        + b"".join(f"#EXTINF:10,\n{i}.vtt\n".encode() for i in range(72))
        + b"#EXT-X-ENDLIST\n"
    )
    active = peak = files = 0

    async def fetch(url):
        nonlocal active, peak, files
        if url == MASTER:
            return MASTER_DATA
        if url == TRACK:
            return track
        files += 1
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0)
        active -= 1
        return vtt(int(url.split("/")[-1].split(".")[0]) * 900000, "00:01.000", "00:02.000")

    transcript = asyncio.run(ingest(ITEM, fetch, tmp_path))
    assert peak == 4 and files == 72
    source = tmp_path / "blobs" / transcript.cues[0].source_refs[0].blob_sha256
    source.write_bytes(b"damaged")
    assert asyncio.run(ingest(ITEM, fetch, tmp_path)) == transcript
    assert files == 73
    assert verify(tmp_path, ASSET, transcript.revision) == transcript
