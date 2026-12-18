"""Generate a private, self-contained listening worksheet for probed revisions."""

import json
from contextlib import closing
from html import escape
from urllib.parse import urlsplit

from .captions import stamp
from .ingest import write
from .montana import uuid
from .store import connect
from .verify import verify


def worksheet(root):
    sections = []
    with closing(connect(root)) as db:
        titles = dict(db.execute("SELECT id,title FROM stream_items"))
    for path in sorted((root / "recordings").glob("*/revisions/*/timing.json")):
        asset = path.parents[2].name
        revision = path.parent.name
        transcript = verify(root, asset, revision)
        cues = {cue.cue_id: cue for cue in transcript.cues}
        timing = json.loads(path.read_bytes())
        player = timing["player"]
        item_id = urlsplit(player).path.split("/")[-1]
        if (
            not uuid(item_id)
            or player != "https://streaming-video.legmt.gov/browse/item/" + item_id
            or timing["revision"] != revision
        ):
            raise ValueError("invalid timing report")
        rows = []
        for sample in timing["samples"]:
            if not sample["cue_id"]:
                continue
            cue = cues[sample["cue_id"]]
            start = stamp(cue.start_ms)
            seek = stamp(max(0, cue.start_ms - 10000)).split(".")[0]
            rows.append(f"""
            <tr data-id="{escape(cue.cue_id)}" data-ms="{cue.start_ms}">
            <td><strong>{start}</strong><br><a href="{player}?videoPlayback=true&amp;timeCode={seek}"
            target="_blank" rel="noopener noreferrer">Play from {seek} ↗</a></td>
            <td>{escape(cue.text)}</td>
            <td><input type="text" placeholder="hh:mm:ss.sss" aria-label="Speech onset for {start}"
             pattern="[0-9]{{2}}:[0-5][0-9]:[0-5][0-9]([.][0-9]{{1,3}})?"></td>
            <td><output>—</output></td>
            <td><input aria-label="Review notes for {start}" placeholder="Notes or uncertainty"></td></tr>""")
        sections.append(f"""<section data-asset="{asset}" data-revision="{revision}">
        <h2><a target="_blank" rel="noopener noreferrer" href="{player}">{escape(titles.get(item_id) or asset[:8])} ↗</a>
        <small>{stamp(transcript.duration_ms or 0)} · {len(transcript.cues):,} cues</small></h2>
        <table><thead><tr><th>Caption start</th><th>Automated caption</th><th>Heard at</th>
        <th>Error (ms)</th><th>Notes</th></tr></thead><tbody>{"".join(rows)}</tbody></table></section>""")
    if not sections:
        raise ValueError("probe a local transcript first")
    output = root / "listening.html"
    write(output, (HEADER + "".join(sections) + FOOTER).encode())
    return output


HEADER = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Archive timing review</title>
<style>
body{font:16px/1.5 system-ui;color:#162f38;background:#f4f5f1;max-width:1120px;margin:4vw auto;padding:1rem}
section{background:white;padding:1.25rem;overflow:auto;margin:2rem 0;border-top:4px solid #10645b}
h1,h2{margin:0 0 1rem}small{font-size:15px;font-weight:400;margin-left:1em}
a{color:#006359}table{width:100%;border-collapse:collapse;text-align:left}
td,th{padding:.75rem;border-top:1px solid #ccd7d5;vertical-align:top}
td:first-child,output{white-space:nowrap;font-variant-numeric:tabular-nums}
input,button{padding:.65rem;font:inherit;border:1px solid #829695;border-radius:.25rem}
input:invalid{border-color:#b24313}td:nth-child(3) input{width:8em}
button{background:#10645b;color:white;cursor:pointer}
</style>
<main><h1>Archive timing review</h1>
<p>Open each sample in the Legislature’s player. Check that it seeks to the requested time, or seek manually.
Listen for the first word of the caption and enter the player time as hh:mm:ss.sss.
A positive error means the caption appears late. Leave the time empty if the words are unclear and add a note.</p>
<form>"""
FOOTER = """<button>Save review as JSON</button>
<p>Keep this page open until you save. Your entries stay in this browser tab.</p></form></main>
<script>
const form=document.querySelector('form');
const events=form.hasAttribute('data-events');
function measure(row){
 const [onset,note]=row.querySelectorAll('input');
 const parts=onset.value.split(':').map(Number);
 const actual=onset.value && onset.validity.valid ?
 Math.round((3600*parts[0]+60*parts[1]+parts[2])*1000) : null;
 const start=Number(row.dataset.ms);
 const error=actual===null?null:start-actual;
 row.querySelector('output').value=error===null?'—':String(error);
 const result={...row.closest('section').dataset,observed_ms:actual,error_ms:error,notes:note.value};
 if(events){
   const reported=Number(row.dataset.reported);
   return {...result,marker_id:Number(row.dataset.id),wall_time:row.dataset.time,
    label:row.querySelector('td:nth-child(2) strong').textContent,
    url:row.querySelector('a').href,first_marker_ms:start,reported_start_ms:reported,
    reported_error_ms:actual===null?null:reported-actual,confidence:row.querySelector('select').value};
 }
 return {...result,cue_id:row.dataset.id,caption_ms:start};
}
form.oninput=e=>measure(e.target.closest('tr'));
form.onsubmit=e=>{
 e.preventDefault();
 const rows=Array.from(form.querySelectorAll('tbody tr'),measure);
 const a=document.createElement('a');
 a.href=URL.createObjectURL(new Blob([JSON.stringify(rows,null,2)],{type:'application/json'}));
 a.download=events?'event-review.json':'timing-review.json';
 a.click();
 setTimeout(()=>URL.revokeObjectURL(a.href),1000);
};
</script></html>"""


def event_worksheet(root, meeting_ids):
    """Compare official wall times to actual player positions on the test corpus."""
    with closing(connect(root)) as db:
        targets = db.execute("""SELECT m.meeting_id,m.title,l.asset,l.link_id FROM meetings m
        JOIN meeting_asset_links l ON m.key=l.meeting WHERE m.session_id=2 AND m.kind='standing'
        ORDER BY m.meeting_id""").fetchall()
    sections = []
    found = set()
    for mid, title, asset, link in targets:
        folder = root / "recordings" / asset / "events" / str(link)
        if mid not in meeting_ids or not (folder / "current.json").is_file():
            continue
        revision = json.loads((folder / "current.json").read_text())["revision"]
        data = json.loads((folder / (revision + ".json")).read_bytes())
        if not data["events"] or not data["transcript_revision"]:
            continue
        transcript = verify(root, asset, data["transcript_revision"])
        markers = data["events"]
        bills = [m for m in markers if m["bill_refs"]]
        if not bills:
            continue
        samples = [
            next((m for m in markers if m["type"] == "recess"), bills[0]),
            min(
                bills,
                key=lambda m: abs(
                    m["candidate_offsets"][0]["offset_ms"] - (transcript.duration_ms or 0) / 2
                ),
            ),
            markers[-1],
        ]
        player = f"https://streaming-video.legmt.gov/browse/item/{asset}"
        rows = []
        for marker in samples:
            offsets = {v["method"]: v["offset_ms"] for v in marker["candidate_offsets"]}
            first = offsets["first_marker"]
            reported = offsets["reported_start"]
            seek = stamp(max(0, min(first, reported) - 15_000)).split(".")[0]
            wall = escape(marker["raw_wall_time"])
            ident = marker["official_marker_id"]
            rows.append(f"""
            <tr data-id="{ident}" data-ms="{first}" data-reported="{reported}" data-time="{wall}">
            <td><strong>{stamp(first)}</strong><br><a href="{player}?videoPlayback=true&amp;timeCode={seek}"
            target="_blank" rel="noopener noreferrer">Play from {seek} ↗</a></td>
            <td><strong>{escape(marker["label"])}</strong><br><small>#{ident} · {wall}</small></td>
            <td><input aria-label="Event start for marker {ident}" placeholder="hh:mm:ss.sss"
             pattern="[0-9]{{2}}:[0-5][0-9]:[0-5][0-9]([.][0-9]{{1,3}})?"></td>
            <td><output>—</output></td>
            <td><select aria-label="Confidence for marker {ident}"><option>uncertain</option><option>high</option>
            <option>medium</option><option>low</option></select><br>
            <input aria-label="Notes for marker {ident}" placeholder="Notes"></td></tr>""")
        sections.append(f"""<section data-asset="{asset}" data-revision="{revision}" data-meeting="{mid}">
        <h2><a href="{player}" target="_blank" rel="noopener noreferrer">{escape(title)} ↗</a>
        <small>Meeting {mid}</small></h2>
        <table><thead><tr><th>Candidate</th><th>Official marker</th><th>Heard at</th>
        <th>Error (ms)</th><th>Confidence</th></tr></thead><tbody>{"".join(rows)}</tbody></table></section>""")
        found.add(mid)
    if set(meeting_ids) != found:
        raise ValueError("missing recordings or markers for requested meetings")
    header = (
        HEADER.split("<main>")[0]
        + """<main><h1>Official event timing · February 18, 2025</h1>
    <p>Open each recording and listen for the start of the named event. For bills, use the first introduction of
    that bill during consideration. For recess or adjournment, use the chair’s announcement.
    Enter the player time (hh:mm:ss.sss) and choose confidence. Leave unclear times blank and explain in Notes.</p>
    <p>Check that links seek correctly. If necessary, seek manually near the candidate.
    Positive error means the candidate falls after the actual event. The download includes results for both
    the first-marker and reported-start calculations.</p><form data-events>"""
    )
    output = root / "event-review.html"
    write(output, (header + "".join(sections) + FOOTER).encode())
    return output
