"""Replay saved offline drafts only against matching local evidence."""

import json
import re
from html import escape

from .captions import stamp
from .ingest import fingerprint, write
from .montana import uuid
from .summaries import Reply, Window, summarize
from .verify import revision_dir, verify


class SavedDraft:
    def __init__(self, row):
        self.row = row

    def generate(self, instructions, context):
        if fingerprint(json.loads(context)) != self.row["context_hash"]:
            raise ValueError("draft belongs to another window")
        return Reply(output=json.dumps(self.row["draft"]), model=self.row["model"])


def load_window(root, row):
    context = row["context"]
    asset = context["recording_key"].removeprefix("mtleg:asset:")
    revision = context["transcript_revision"]
    t = verify(root, asset, revision)
    if t.recording_key != context["recording_key"] or t.coverage.caption_status != "complete":
        raise ValueError("unavailable source")
    selection = context["selection"]
    if not re.fullmatch("[a-f0-9]{64}", selection):
        raise ValueError("invalid selection")
    folder = revision_dir(root, asset, revision)
    if context.get("proceeding_key"):
        if row["player"] != asset:
            raise ValueError("historical player mismatch")
        allowed = set()
        for pointer in folder.parents[1].glob("events/*/current.json"):
            events = json.loads(pointer.read_bytes())["revision"]
            directory = pointer.parent / "alignment" / events
            if not (directory / "current.json").exists():
                continue
            if json.loads((directory / "current.json").read_bytes())["revision"] != selection:
                continue
            report = json.loads((directory / (selection + ".json")).read_bytes())
            if fingerprint(report) != selection:
                raise ValueError("changed alignment")
            for section in report["sections"]:
                if section["proceeding"] | {"selection": selection} == context:
                    allowed = set(section["cue_ids"]) - set(section["boundary_cue_ids"])
    else:
        timing = json.loads((folder / "timing.json").read_bytes())
        if timing["player"].split("/")[-1] != row["player"]:
            raise ValueError("reviewed player mismatch")
        report = json.loads((folder / "reviews" / selection / "review.json").read_bytes())
        if fingerprint(report) != selection or context["bill_refs"]:
            raise ValueError("invalid reviewed evidence")
        excluded = {key for span in report["omissions"] for key in span["cue_ids"]}
        allowed = {c.cue_id for c in t.cues} - excluded
    ids = row["cue_ids"]
    cues = [c for c in t.cues if c.cue_id in ids]
    if [c.cue_id for c in cues] != ids or not set(ids) <= allowed:
        raise ValueError("missing or excluded cue")
    return Window.model_validate(
        {k: context[k] for k in Window.model_fields if k in context} | {"cues": cues}
    )


def evaluate_file(path, fixtures, development):
    cards: list[str] = []
    runs = []
    for row in json.loads(path.read_bytes()):
        if row["scope"] not in ("fixtures", "development") or not uuid(row["player"]):
            raise ValueError("invalid scope or player")
        root = fixtures if row["scope"] == "fixtures" else development
        window = load_window(root, row)
        summary, audit = summarize(window, SavedDraft(row))
        if not audit:
            raise ValueError("no speech evidence")
        runs.append(
            {"audit": audit, "summary": summary.model_dump(mode="json") if summary else None}
        )
        cited = {key for claim in summary.claims for key in claim.cue_ids} if summary else set()
        evidence = "".join(
            f'<li class="{"cited" if c.cue_id in cited else ""}">{escape(c.text)}</li>'
            for c in window.cues
        )
        body = " ".join(escape(claim.text) for claim in summary.claims) if summary else "Abstained"
        seek = stamp(max(0, window.cues[0].start_ms - 5000))[:8]
        url = f"https://streaming-video.legmt.gov/browse/item/{row['player']}?videoPlayback=true&amp;timeCode={seek}"
        cards.append(f"""<section data-id="{audit["context_hash"]}" data-output="{audit["output_hash"]}"><h2>{len(cards) + 1}. {escape(row["title"])}</h2>
        <a target="_blank" rel="noopener noreferrer" href="{url}">Listen from {seek} ↗</a>
        <p><strong>{body}</strong></p><p>{escape(" ".join(audit["uncertainties"]))}</p>
        <ol>{evidence}</ol><label>Assessment <select><option value="">Choose</option><option>Supported</option>
        <option>Reasonable abstention</option><option>Unsupported or misleading</option>
        <option>Important omission</option><option>Attribution error</option><option>Unclear audio</option></select></label>
        <label>Notes <input></label></section>""")
    if not runs:
        raise ValueError("empty benchmark")
    dest = (
        fixtures
        / "evaluation"
        / fingerprint([run["audit"]["context_hash"] + run["audit"]["output_hash"] for run in runs])
    )
    if not (dest / "runs.json").exists():
        write(dest / "runs.json", json.dumps(runs, indent=2).encode())
    write(dest / "review.html", (HEADER + "".join(cards) + FOOTER).encode())
    return dest, len(runs), sum(run["summary"] is None for run in runs)


HEADER = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Passage review</title>
<style>body{font:17px/1.5 system-ui;max-width:840px;margin:auto;padding:1rem;background:#f4f5f1;color:#18373b}
section{background:white;border-top:4px solid #10645b;padding:1rem;margin:2rem 0}
li{padding:.15rem .5rem}.cited{background:#d5f5df}button,select,input{font:inherit;padding:.4rem;max-width:100%}
label{display:block;margin:.5rem 0}input{width:75%}a{color:#10645b}</style>
<main><h1>Private passage review</h1><p>Check each draft against the audio. Green highlights the cited captions.
Judge only the selected passage. Note material errors, missed arguments, unsupported names and words the captions missed.
Leave a note if the player fails to seek. Save before closing the tab.</p>"""
FOOTER = """<button>Save assessments as JSON</button></main><script>
document.querySelector('button').onclick=()=>{
 const rows=Array.from(document.querySelectorAll('section'),s=>({context_hash:s.dataset.id,
 output_hash:s.dataset.output,assessment:s.querySelector('select').value,notes:s.querySelector('input').value}));
 const a=document.createElement('a');a.download='passage-review.json';
 a.href=URL.createObjectURL(new Blob([JSON.stringify(rows,null,2)],{type:'application/json'}));
 a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
};</script></html>"""
