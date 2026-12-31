"""Offline first. Sync is the only network-capable reference operation."""

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

import typer
from pydantic import ValidationError

from . import assessment, assignments, references
from .hearing import bind_hearing
from .store import connect
from .targets import ROOT
from .tracker import Problem

app = typer.Typer(no_args_is_help=True)


@contextmanager
def database(ctx, benchmark):
    root = ROOT / "attribution" if benchmark else ctx.obj.root
    try:
        with closing(connect(root)) as db:
            yield db
    except ValidationError as exc:
        raise typer.BadParameter(
            f"invalid private file ({exc.error_count()} validation errors)"
        ) from None
    except Problem as exc:
        raise typer.BadParameter(exc.code) from None
    except (TypeError, KeyError, IndexError, sqlite3.Error, UnicodeError) as exc:
        raise typer.BadParameter(f"invalid private data ({type(exc).__name__})") from None
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from None


@app.command()
def sync(
    ctx: typer.Context,
    session: int = 3,
    local: Path | None = None,
    benchmark: bool = False,
    due: bool = False,
):
    """Import an exact local pair or check configured Tracker HTTPS."""
    if benchmark != (session == 2):
        raise typer.BadParameter("use --benchmark only for session 2")
    with database(ctx, benchmark) as db:
        typer.echo(references.sync(db, ctx.obj, session, local, due=due))


@app.command()
def propose(
    ctx: typer.Context,
    asset: str | None = None,
    benchmark: bool = False,
    snapshot: str | None = None,
    job_path: Path | None = None,
    floor: bool = False,
    meeting_file: Path | None = None,
):
    """Freeze proposals on one eligible archive or the pinned private hearing."""
    if meeting_file and (not benchmark or floor or not snapshot):
        raise typer.BadParameter("meeting-file requires --benchmark --snapshot for Judiciary")
    if benchmark == bool(asset) or ((job_path or floor) and not benchmark):
        raise typer.BadParameter("choose --asset or --benchmark")
    with database(ctx, benchmark) as db:
        data = (
            assignments.benchmark(job_path, floor=floor)
            if benchmark
            else assignments.archive(db, ctx.obj, asset)
        )
        if meeting_file:
            data = bind_hearing(db, data, snapshot, meeting_file)
        typer.echo(assignments.propose(db, data, ctx.obj.reference_minutes, snapshot))


def write_once(path, raw):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() == raw:
        return
    with path.open("xb") as f:
        f.write(raw)


@app.command()
def worksheet(ctx: typer.Context, run: str, benchmark: bool = False, assisted: bool = False):
    """Anonymous by default. Assisted proposals use a separate worksheet."""
    with database(ctx, benchmark) as db:
        source, p = assignments.frozen(db, run)
        rows = assignments.history(db, run)
        root = ROOT / "attribution" if benchmark else ctx.obj.root
        folder = root / "worksheets" / run
        audio = (
            ROOT / "historical" / source["asset"] / source["audio"]
            if benchmark
            else root / "audio" / source["asset"] / source["audio"]
        )
        data = {
            "source": source,
            "run": run,
            "audio": os.path.relpath(audio, folder),
            "assisted": assisted,
        }
        if assisted:
            data.update(
                predictions=p,
                corrected=assignments.corrected_names(source, p, assignments.decisions(rows)),
                previous=len(rows),
                decisions=list(assignments.decisions(rows).values()),
            )
        else:
            data["source"] = {
                "origin": source["origin"],
                "turns": [
                    {k: t[k] for k in ("id", "speaker", "start_ms", "end_ms")}
                    for t in source["turns"]
                ],
            }
        page = (
            Path(__file__)
            .with_name("attribution.html")
            .read_text()
            .replace("__PAYLOAD__", json.dumps(data).replace("<", "\\u003c"))
        )
        path = folder / (f"assisted-{len(rows)}.html" if assisted else "independent.html")
        if path.exists() and path.read_bytes() != page.encode():
            from .store import digest

            path = path.with_stem(path.stem + "-" + digest(page.encode())[:12])
        write_once(path, page.encode())
        typer.echo(path.resolve())


@app.command("import")
def import_review(ctx: typer.Context, file: Path, benchmark: bool = False):
    with database(ctx, benchmark) as db:
        typer.echo(assignments.submit(db, file.read_bytes()))


@app.command()
def report(
    ctx: typer.Context,
    run: str,
    benchmark: bool = False,
    labels: Path | None = None,
    output: Path | None = None,
    compare_to: str | None = None,
):
    with database(ctx, benchmark) as db:
        raw = labels.read_bytes() if labels else None
        result = (
            assessment.compare(db, run, compare_to, raw)
            if compare_to
            else assessment.report(db, run, raw)
        )
        text = json.dumps(result, indent=2)
        if output:
            write_once(output, text.encode())
        else:
            typer.echo(text)


@app.command()
def activate(ctx: typer.Context, run: str, version: int, benchmark: bool = False):
    with database(ctx, benchmark) as db:
        typer.echo(assignments.activate(db, run, version))


@app.command()
def revoke(ctx: typer.Context, release: str, reason: str, benchmark: bool = False):
    with database(ctx, benchmark) as db:
        assignments.revoke(db, release, reason)
