import asyncio
import json
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated
from uuid import uuid4

import httpx
import typer

from .analysis_cli import app as analysis_app
from .attribution_cli import app as attribution_app
from .bench_cli import audio, benchmark
from .canonical_cli import app as canonical_app
from .canonical_cli import serve
from .client import Client
from .config import Settings
from .replay import replay as load_capture
from .store import Queue, connect

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)
app.add_typer(analysis_app, name="analysis")
app.add_typer(attribution_app, name="attribution")
app.add_typer(audio, name="audio")
app.add_typer(benchmark, name="benchmark")
app.add_typer(canonical_app, name="canonical")
app.command()(serve)


@app.callback()
def main(
    ctx: typer.Context,
    config: Annotated[Path, typer.Option(exists=True)] = Path("config/development.toml"),
):
    ctx.obj = Settings.read(config)


@app.command()
def replay(ctx: typer.Context, bundle: Annotated[Path, typer.Option(exists=True)]):
    """Replay private collector metadata or reduced JSONL offline."""
    s = ctx.obj
    if s.environment != "fixtures":
        raise typer.BadParameter("use fixtures configuration")
    db = connect(s.root)
    typer.echo(f"Processed {load_capture(db, s, bundle)} observations")
    status(ctx)


@app.command()
def status(ctx: typer.Context):
    """Report local state and unresolved work."""
    db = connect(ctx.obj.root)
    from .references import health

    typer.echo("reference_sync " + json.dumps(health(db, ctx.obj.reference_minutes)))
    typer.echo(
        "reference_refresh "
        + json.dumps([r[0] for r in db.execute("SELECT session FROM reference_refresh")])
    )
    for table, column in [
        ("jobs", "state"),
        ("audio_work", "state"),
        ("stream_items", "state"),
        ("meetings", "status"),
        ("transcript_revisions", "caption_status"),
        ("source_observations", "outcome"),
    ]:
        counts = dict(db.execute(f"SELECT {column},count(*) FROM {table} GROUP BY {column}"))
        typer.echo(f"{table} {json.dumps(counts, sort_keys=True)}")
    for job in db.execute("SELECT id,type,state,last_error FROM jobs WHERE state!='done'"):
        typer.echo(json.dumps(dict(job)))


@app.command()
def retry(ctx: typer.Context, job_id: int):
    """Make a failed or delayed job available to the next worker."""
    if not Queue(connect(ctx.obj.root)).retry(job_id):
        raise typer.BadParameter("no matching failed or queued job")


async def run(settings, queue):
    async with httpx.AsyncClient(timeout=15, trust_env=False) as http:
        await Client(http, settings, queue).drain(str(uuid4()))


@app.command()
def worker(ctx: typer.Context):
    """Process available jobs once, including retries due now."""
    s = ctx.obj
    if s.environment == "fixtures":
        raise typer.BadParameter("fixtures are offline")
    db = connect(s.root)
    asyncio.run(run(s, Queue(db, s.max_attempts)))
    status(ctx)
    if db.execute("SELECT 1 FROM jobs WHERE state!='done'").fetchone():
        raise typer.Exit(1)


@app.command()
def discover(ctx: typer.Context, from_date: str = typer.Option(..., "--from"), session_id: int = 3):
    """Discover one Montana calendar day and drain pending metadata jobs."""
    s = ctx.obj
    if s.environment == "fixtures":
        raise typer.BadParameter("use replay for fixtures")
    try:
        day = date.fromisoformat(from_date)
        s.check(day, session_id)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    db = connect(s.root)
    revision = f"{day}/{datetime.now(UTC).isoformat()}"
    with db:
        Queue(db).add("discover", day.isoformat(), revision, {"session": session_id}, priority=20)
    worker(ctx)


def report(asset, result):
    if isinstance(result, str):
        typer.echo(f"{asset} error {result}")
        return
    c = result.coverage
    typer.echo(
        f"{asset} {c.caption_status} {c.parsed_segments}/{c.expected_segments} files, "
        f"{len(result.cues)} cues, {result.duration_ms} ms, timeline {result.timeline_status}, revision {result.revision}"
    )


@app.command()
def captions(ctx: typer.Context, bundle: Annotated[Path, typer.Option(exists=True)]):
    """Process captured WebVTT and HLS bodies offline."""
    from .replay import replay_media

    if ctx.obj.environment != "fixtures":
        raise typer.BadParameter("only fixtures support ZIP replay")

    async def process():
        from .verify import verify as check

        errors = 0
        async for asset, result in replay_media(ctx.obj, bundle):
            if isinstance(result, str):
                errors += 1
            else:
                check(ctx.obj.root, asset, result.revision)
            report(asset, result)
        if errors:
            raise typer.Exit(1)

    asyncio.run(process())


@app.command()
def pilot(ctx: typer.Context, item_id: str, asset_id: str):
    """Fetch captions for one selected dated archive, with a pinned asset ID."""
    import time

    from .ingest import Download, Missing, ingest, write
    from .montana import STREAM, listing_date, observe_item, record, uuid
    from .replay import sanitize

    s = ctx.obj
    if s.environment != "development" or not uuid(item_id) or not uuid(asset_id):
        raise typer.BadParameter("pilot requires development and valid item and asset UUIDs")

    async def process():
        start = time.monotonic()
        async with httpx.AsyncClient(timeout=15, trust_env=False) as http:
            url = STREAM + "/item/" + item_id
            async with http.stream("GET", url) as response:
                response.raise_for_status()
                raw = bytearray()
                async for chunk in response.aiter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 1024**2:
                        raise Missing("oversized item")
            item = json.loads(raw)
            day = listing_date(item["title"])
            if (
                not day
                or uuid(item.get("itemId")) != item_id
                or uuid((item.get("video") or {}).get("assetId")) != asset_id
            ):
                raise Missing("item date or asset mismatch")
            s.check(day, 3)
            if (
                day.year == 2026
                and (item.get("committee") or {}).get("description") not in s.nonstanding_codes
            ):
                raise Missing("committee outside pilot scope")
            db = connect(s.root)
            at = datetime.now(UTC).isoformat()
            with db:
                target, state = observe_item(db, item, at)
                record(db, s.root, at, "GET", url, None, 200, sanitize(item), "ok", target, state)
            fetch = Download(http)
            result = await ingest(item, fetch, s.root)
            from .verify import verify as check

            check(s.root, asset_id, result.revision)
            report(asset_id, result)
            stats = {
                "started_at": at,
                "seconds": round(time.monotonic() - start, 3),
                "media_requests": fetch.requests,
                "media_bytes": fetch.size,
                "revision": result.revision,
            }
            write(
                s.root / "recordings" / asset_id / "runs" / (at + ".json"),
                json.dumps(stats).encode(),
            )
            typer.echo(json.dumps(stats))
            if result.coverage.caption_status != "complete":
                raise typer.Exit(1)

    try:
        asyncio.run(process())
    except (ValueError, Missing, httpx.HTTPError) as exc:
        raise typer.BadParameter(str(exc)) from None


@app.command()
def verify(ctx: typer.Context, asset_id: str, revision: str):
    """Check local file hashes, cue evidence and coverage. Index the verified files."""
    from .verify import verify as check

    try:
        report(asset_id, check(ctx.obj.root, asset_id, revision))
    except (OSError, ValueError, KeyError) as exc:
        raise typer.BadParameter(str(exc)) from None


@app.command()
def probe(ctx: typer.Context, asset_id: str, revision: str):
    """Compare video and caption clocks on selected segments using FFprobe."""
    import subprocess

    from .ingest import Download, Missing
    from .probe import probe as sample

    if ctx.obj.environment != "development":
        raise typer.BadParameter("probe requires development")

    async def process():
        async with httpx.AsyncClient(timeout=15, trust_env=False) as http:
            for point in await sample(ctx.obj.root, asset_id, revision, Download(http)):
                typer.echo(
                    f"sequence {point['sequence']} video minus caption {point['delta_ticks']} ticks"
                )

    try:
        asyncio.run(process())
    except (ValueError, Missing, KeyError, OSError, subprocess.SubprocessError) as exc:
        raise typer.BadParameter(str(exc)) from None


@app.command()
def worksheet(ctx: typer.Context):
    """Build a private listening worksheet from locally probed recordings."""
    from .listening import worksheet as build

    try:
        typer.echo(build(ctx.obj.root).resolve())
    except (ValueError, KeyError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from None


@app.command()
def review(ctx: typer.Context, worksheet: Path, decisions: Path):
    """Validate timing measurements and build private, provisional cue selections."""
    from .review import apply_review

    try:
        for folder, report, _ in apply_review(ctx.obj.root, worksheet, decisions):
            typer.echo(
                f"{folder} kept {report['kept_count']}/{report['source_count']}, speech errors in ms {report['speech_errors_ms']}"
            )
    except (KeyError, ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from None


@app.command()
def events(ctx: typer.Context, bundle: Annotated[Path, typer.Option(exists=True)]):
    """Replay captured official media links and markers after metadata and caption replay."""
    from .events import historical

    s = ctx.obj
    rows = historical(connect(s.root), s, bundle)
    typer.echo(f"{len(rows)} recordings, {sum(len(r['events']) for r in rows)} official markers")


@app.command()
def refresh(ctx: typer.Context, day: str, kind: str):
    """Refresh official meeting links and markers for one Montana date and meeting kind."""
    from .montana import KINDS

    s = ctx.obj
    if s.environment == "fixtures" or kind not in KINDS:
        raise typer.BadParameter("use standing or nonstanding with a network configuration")
    try:
        day = date.fromisoformat(day).isoformat()
        s.check(date.fromisoformat(day), 3)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from None
    db = connect(s.root)
    with db:
        Queue(db).add(
            "reconcile_events", day, f"{day}/{datetime.now(UTC).isoformat()}", {"kind": kind}
        )
    worker(ctx)


@app.command()
def event_worksheet(ctx: typer.Context):
    """Prepare the February 18 historical alignment evaluation."""
    from .listening import event_worksheet as build

    if ctx.obj.environment != "fixtures":
        raise typer.BadParameter("historical evaluation requires fixtures")
    typer.echo(build(ctx.obj.root, [629, 1512, 1513]).resolve())


@app.command()
def align(ctx: typer.Context, review_file: Path):
    """Evaluate a saved official event review against its exact local revisions."""
    from .alignment import align as evaluate_review
    from .alignment import navigation

    try:
        if ctx.obj.environment != "fixtures":
            raise ValueError("historical alignment requires fixtures")
        typer.echo(json.dumps(evaluate_review(ctx.obj.root, review_file), indent=2))
        typer.echo(navigation(ctx.obj.root, review_file).resolve())
    except (ValueError, OSError, KeyError) as exc:
        raise typer.BadParameter(str(exc)) from None


@app.command()
def evaluate(ctx: typer.Context, drafts: Path):
    """Check private saved drafts against local evidence, without external calls."""
    from .evaluation import evaluate_file

    if ctx.obj.environment != "fixtures":
        raise typer.BadParameter("evaluation requires fixtures")
    try:
        folder, total, skipped = evaluate_file(drafts, ctx.obj.root, Path(".state/development"))
        typer.echo(f"{total} passages, {skipped} abstentions. {(folder / 'review.html').resolve()}")
    except (ValueError, OSError, KeyError) as exc:
        raise typer.BadParameter(str(exc)) from None
