"""Private request/reply files. No default network or model execution."""

import hashlib
import json
import subprocess
import tempfile
from pathlib import Path
from typing import Annotated

import typer

from . import analysis
from .analysis_review import review
from .attribution_cli import database, write_once
from .references import parse, require
from .store import canonical
from .summaries import Reply
from .targets import ROOT

app = typer.Typer(no_args_is_help=True)


def selection(text):
    if text is None:
        return None
    ids: set[int] = set()
    for value in text.split(","):
        first, _, last = value.partition("-")
        lo, hi = int(first), int(last or first)
        require(1 <= lo <= hi <= 100000, "invalid sample range")
        ids.update(range(lo, hi + 1))
    return ids


def local_reply(model_path, req):
    """Run a local GGUF model without prompt data on the command line."""
    with tempfile.TemporaryDirectory() as tmp:
        prompt = Path(tmp) / "prompt.txt"
        schema = Path(tmp) / "schema.json"
        schema.write_text(canonical(req["schema"]))
        prompt.write_text(
            req["instructions"]
            + "\nJSON schema:\n"
            + canonical(req["schema"])
            + "\nEvidence:\n"
            + canonical(req["context"])
            + "\nJSON answer:\n"
        )
        result = subprocess.run(
            [
                "llama-completion",
                "--offline",
                "--model",
                str(model_path.resolve()),
                "--no-conversation",
                "--no-display-prompt",
                "--no-escape",
                "--log-disable",
                "--no-perf",
                "--no-context-shift",
                "--temp",
                "0",
                "--predict",
                "8192",
                "--ctx-size",
                "0",
                "--json-schema-file",
                str(schema),
                "--file",
                str(prompt),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=1800,
            check=True,
        )
        output = result.stdout.decode().strip().removesuffix("[end of text]").strip()
        return canonical(
            {"request_id": req["request_id"], "model": req["model"], "output": output}
        ).encode()


class Files:
    def __init__(self, folder, generator=None, gguf=None):
        self.gguf = gguf
        self.folder = folder
        self.generator = generator
        self.pending = 0
        self.unsaved = None

    def accepted(self):
        if self.unsaved:
            write_once(*self.unsaved)
            self.unsaved = None

    def __call__(self, req):
        key = req["request_id"]
        data = canonical(req).encode()
        write_once(self.folder / (key + ".request.json"), data)
        path = self.folder / (key + ".reply.json")
        if not path.exists():
            if self.generator is None and self.gguf is None:
                self.pending += 1
                return None
            try:
                if self.gguf:
                    raw = local_reply(self.gguf, req)
                else:
                    result = subprocess.run(
                        [str(self.generator.resolve())],
                        input=data,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        timeout=600,
                        check=True,
                    )
                    raw = result.stdout
            except subprocess.SubprocessError:
                raise ValueError("local generator failed, no reply saved") from None
        else:
            raw = path.read_bytes()
        obj = parse(raw)
        require(isinstance(obj, dict) and obj.pop("request_id", None) == key, "wrong request ID")
        reply = Reply.model_validate(obj)
        require(reply.model == req["model"], "unexpected model")
        if not path.exists():
            self.unsaved = (path, raw)
        return reply


@app.command()
def build(
    ctx: typer.Context,
    run: str,
    model: str = typer.Option(...),
    benchmark: bool = False,
    section: str | None = None,
    sample: str | None = None,
    gguf: Annotated[Path | None, typer.Option(exists=True, dir_okay=False)] = None,
    generator: Annotated[Path | None, typer.Option(exists=True, dir_okay=False)] = None,
):
    """Write missing requests, consume matching replies, then stage a private draft."""
    with database(ctx, benchmark) as db:
        require(model.strip(), "model required")
        plan = analysis.prepare(db, ctx.obj, run, section, selection(sample))
        folder = (ROOT / "attribution" if benchmark else ctx.obj.root) / "analysis" / run
        require(not (gguf and generator), "choose a single generator")
        if gguf:
            with gguf.open("rb") as f:
                model += "@" + hashlib.file_digest(f, "sha256").hexdigest()
        files = Files(folder, generator, gguf)
        result = analysis.execute(plan, model, files)
        if result is None:
            typer.echo(f"{files.pending} pending requests in {folder}")
            return
        identifier = analysis.stage(db, result)
        path = folder / (identifier + ".draft.json")
        write_once(path, json.dumps(result, indent=2, ensure_ascii=False).encode())
        typer.echo(path)
        page = folder / (identifier + ".html")
        html = review(db, ctx.obj, result, page)
        if page.exists() and page.read_bytes() != html:
            page = page.with_stem(identifier + "-" + hashlib.sha256(html).hexdigest()[:12])
        write_once(page, html)
        typer.echo(page)


@app.command()
def approve(ctx: typer.Context, draft: str, reviewer: str = typer.Option(...)):
    """Allow a reviewed full recording or section in the private API."""
    with database(ctx, False) as db:
        analysis.decide(db, ctx.obj, draft, reviewer, "approve")


@app.command()
def withdraw(ctx: typer.Context, draft: str, reviewer: str = typer.Option(...)):
    with database(ctx, False) as db:
        analysis.decide(db, ctx.obj, draft, reviewer, "withdraw")


@app.command()
def evaluate(ctx: typer.Context, draft: str, labels: Path, benchmark: bool = False):
    """Compare names at record anchors with matching independent speaker labels."""
    with database(ctx, benchmark) as db:
        typer.echo(json.dumps(analysis.evaluate(db, draft, labels.read_bytes())))
