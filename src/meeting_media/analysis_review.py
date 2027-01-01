"""Self-contained private listening index. Transcript and model text are untrusted."""

import os
from html import escape

from .analysis import Appearance, citations, legislator_proposals
from .assignments import frozen
from .targets import ROOT


def review(db, settings, body, path):
    source, predictions = frozen(db, body["run"])
    leads = legislator_proposals(predictions, body["turn_ids"])
    base = ROOT / "historical" if source["environment"] == "benchmark" else settings.root / "audio"
    audio = base / source["asset"] / source["audio"]
    relative = os.path.relpath(audio, path.parent)
    turns = {t["id"]: t for t in source["turns"]}

    def links(ids):
        buttons = []
        for i in sorted(ids):
            t = turns[i]
            start = max(0, t["start_ms"] - source["origin"] - 350) / 1000
            end = (t["end_ms"] - source["origin"] + 350) / 1000
            seconds = t["start_ms"] // 1000
            stamp = f"{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}"
            buttons.append(
                f'<button data-start="{start}" data-end="{end}">▶ {stamp} · #{i}</button>'
            )
        return " ".join(buttons)

    def line(label, text, ids):
        return f"<p><b>{escape(label.capitalize())}</b> {escape(text)} {links(ids)}</p>"

    heading = "Selected excerpts" if body["sample"] else body["section"] or "Recording"
    parts = [
        """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Private analysis review</title><style>
body{max-width:900px;margin:auto;padding:20px;background:#f3f5ef;color:#173c34;font:16px/1.55 system-ui}
header{position:sticky;top:0;background:#f3f5ef;padding:10px 0}section{background:white;padding:18px;margin:16px 0;border-radius:12px}
h1,h2,p{margin:8px 0}h2{font-size:19px}button{padding:6px 9px;border:0;border-radius:6px;background:#175847;color:white;cursor:pointer}
audio{width:100%}summary{cursor:pointer}#quote{max-height:8em;overflow:auto}small{color:#486158}body{overflow-wrap:anywhere}
</style><small>PRIVATE · UNREVIEWED</small>""",
        f"<h1>{escape(source['meeting']['title'])} · {escape(heading)}</h1>",
        f"<small>{escape(body['model'])} · {len(body['turn_ids'])} turns · {len(body['records'])} records</small>",
        "<p>Check each claim against its numbered turns. Names reflect the transcript. A role alone does not establish representation. Positions belong to the speaker.</p>",
        f'<header><audio controls preload="metadata" src="{escape(relative)}"></audio><div id="quote"></div></header>',
        "<section><h2>Summary</h2>",
    ]
    cited = set()
    for point in body["points"]:
        parts.append(line(point["kind"], point["text"], point["turns"]))
        cited.update(point["turns"])
    parts.append("</section><h2>Evidence by appearance</h2>")

    for record in body["records"]:
        ids = citations(Appearance.model_validate(record))
        cited.update(ids)
        name = record["name"]
        label = escape(name["text"]) if name else "Name unresolved"
        parts.append(f"<section><h2>{label} · turn {record['anchor']}</h2>")
        lead = leads.get(record["anchor"])
        if lead:
            parts.append(
                line(
                    "Roster proposal (unverified)",
                    " · ".join(filter(None, [lead["name"], lead["district"], lead["reason"]])),
                    [record["anchor"]],
                )
            )
        if name:
            parts.append(line("introduction", name["text"], name["turns"]))
        if record["personal"]:
            parts.append(line("capacity", "Speaking personally", record["personal"]))
        for a in record["affiliations"]:
            parts.append(
                line(
                    a["relationship"],
                    " · ".join(filter(None, [a["role"], a["organization"]])),
                    a["turns"],
                )
            )
        pos = record["position"]
        if pos:
            parts.append(
                line(
                    "position",
                    " · ".join(filter(None, [pos["value"], pos["scope"], pos["qualification"]])),
                    pos["turns"],
                )
            )
        else:
            parts.append("<small>No position extracted</small>")
        for o in record["observations"]:
            parts.append(line(o["kind"], o["text"], o["turns"]))
        parts.append("</section>")
    parts.append("<details><summary>Original transcript evidence</summary>")
    for i in sorted(cited):
        parts.append(f'<p id="t{i}">#{i} · {escape(turns[i]["text"])}</p>')
    parts.append("""</details><script>
const player=document.querySelector('audio');
for(const b of document.querySelectorAll('button')) b.onclick=()=>{
 const id=b.textContent.split('#').pop();
 document.querySelector('#quote').textContent=document.getElementById('t'+id).textContent;
 player.currentTime=Number(b.dataset.start);
 player.ontimeupdate=()=>{if(player.currentTime>=Number(b.dataset.end)){player.pause();player.ontimeupdate=null}};
 player.play()
};
</script></html>""")
    return "".join(parts).encode()
