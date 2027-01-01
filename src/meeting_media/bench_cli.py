import asyncio
import json
import subprocess
from pathlib import Path

import httpx
import typer

from .audio import acquire
from .ingest import Missing
from .targets import TARGETS, inventory

audio = typer.Typer()
benchmark = typer.Typer()


@benchmark.command("inventory")
def show_inventory():
    """Print exact selected identifiers from the local allowlist and fixture database."""
    typer.echo(json.dumps({n: inventory(n) for n in TARGETS}, indent=2))


def names(value):
    selected = list(dict.fromkeys(value.split(",")))
    if not set(selected) <= TARGETS.keys():
        raise typer.BadParameter("select from " + ",".join(TARGETS))
    return selected


@audio.command("plan")
def plan(targets: str = "judiciary"):
    for name in names(targets):
        typer.echo(json.dumps(inventory(name)))


@audio.command("acquire")
def download(ctx: typer.Context, targets: str = "judiciary", fresh: bool = False):
    if ctx.obj.environment != "development":
        raise typer.BadParameter("use development for private acquisitions")
    for name in names(targets):
        try:
            data = asyncio.run(acquire(name, ctx.obj, typer.echo, fresh=fresh))
            typer.echo(f"{name} {data['file']} {data['duration_ms']} ms")
        except Missing as exc:
            raise typer.BadParameter(str(exc)) from None
        except (OSError, httpx.HTTPError, KeyError, ValueError, subprocess.SubprocessError) as exc:
            raise typer.BadParameter(f"{name} acquisition stopped ({type(exc).__name__})") from None


@audio.command("worksheet")
def alignment(targets: str = "judiciary"):
    from .audio import worksheet

    for name in names(targets):
        typer.echo(worksheet(name).resolve())


def inputs(targets, mode, prepare=False):
    from .samples import samples

    try:
        return samples(names(targets), mode, prepare)
    except (Missing, ValueError, OSError, KeyError, subprocess.SubprocessError) as exc:
        raise typer.BadParameter(f"Check selected audio and preparation: {exc}") from None


@benchmark.command()
def prepare(targets: str = "judiciary", mode: str = "short"):
    """Generate lossless clips from verified local audio without network requests."""
    for a in inputs(targets, mode, True):
        typer.echo(json.dumps(a.identity))


def vendors(providers):
    from .asr import PROVIDERS

    selected = list(dict.fromkeys(providers.split(",")))
    if not set(selected) <= PROVIDERS.keys():
        raise typer.BadParameter("select from " + ",".join(PROVIDERS))
    return selected


@benchmark.command("plan")
def costs(
    targets: str = "judiciary",
    mode: str = "short",
    providers: str = "assemblyai,elevenlabs,deepgram",
):
    """Offline input hashes, settings and conservative estimated charges."""
    from .asr import plan
    from .trials import total

    rows = [plan(a, p) for a in inputs(targets, mode) for p in vendors(providers)]
    typer.echo(
        json.dumps({"jobs": rows, "estimated_usd": str(total(rows)), "vendor_cap": False}, indent=2)
    )


@benchmark.command("run")
def run_trials(
    ctx: typer.Context,
    providers: str = typer.Option(...),
    targets: str = "judiciary",
    mode: str = "short",
    execute: bool = False,
    confirm_account_limits: bool = False,
    max_estimated_usd: str = "0",
):
    """Execute paid trials only with explicit opt-in, limits confirmation and budget."""
    from decimal import Decimal, InvalidOperation

    from .targets import ROOT
    from .trials import execute as submit

    if ctx.obj.environment != "development":
        raise typer.BadParameter("use development for private trials")
    selected = vendors(providers)
    if not execute:
        costs(targets, mode, providers)
        return
    try:
        rows = submit(
            ROOT,
            inputs(targets, mode),
            selected,
            execute=True,
            confirmed=confirm_account_limits,
            budget=Decimal(max_estimated_usd),
        )
    except (ValueError, InvalidOperation) as exc:
        raise typer.BadParameter(str(exc)) from None
    for row in rows:
        typer.echo(f"{row['job']} {row['state']}")
    if any(row["state"] != "complete" for row in rows):
        raise typer.Exit(1)


@benchmark.command("billing")
def billing(job: str, actual_usd: str):
    """Record a known dashboard charge for a local job, without contacting a provider."""
    from decimal import Decimal, InvalidOperation

    from .targets import ROOT
    from .trials import connect_trials

    try:
        amount = Decimal(actual_usd)
        if not amount.is_finite() or amount < 0:
            raise InvalidOperation
    except InvalidOperation:
        raise typer.BadParameter("expected nonnegative USD") from None
    db = connect_trials(ROOT)
    with db:
        if not db.execute(
            "UPDATE trials SET actual_usd=? WHERE job=?", (str(amount), job)
        ).rowcount:
            raise typer.BadParameter("unknown job")


def compare(targets, mode, providers, seed, annotations=None, review_only=False):
    from .comparison import dataset, review
    from .report import report
    from .targets import ROOT

    try:
        data = dataset(ROOT, inputs(targets, mode), mode, vendors(providers), seed)
        if review_only:
            typer.echo(review(ROOT, data).resolve())
        else:
            dest = report(ROOT, data, json.loads(annotations.read_bytes()) if annotations else None)
            typer.echo((dest.parent / "review.html").resolve())
            for file in ("report.md", "report.json", "reading.txt", "diagnostics.zip"):
                typer.echo((dest / file).resolve())
    except (Missing, OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise typer.BadParameter(f"Check inputs and annotations: {exc}") from None


@benchmark.command("review")
def worksheet(
    targets: str = "judiciary",
    mode: str = "short",
    providers: str = "assemblyai,elevenlabs,deepgram",
    seed: int = 42,
):
    """Build a private listening worksheet for the exact local candidates."""
    compare(targets, mode, providers, seed, review_only=True)


@benchmark.command("report")
def summary(
    targets: str = "judiciary",
    mode: str = "short",
    providers: str = "assemblyai,elevenlabs,deepgram",
    seed: int = 42,
    annotations: Path | None = None,
):
    """Build a local comparison and sanitized diagnostic ZIP, or preview without scoring."""
    compare(targets, mode, providers, seed, annotations)


@benchmark.command()
def workflow(
    ctx: typer.Context,
    targets: str = "judiciary",
    mode: str = "short",
    providers: str | None = None,
    seed: int = 42,
    annotations: Path | None = None,
    acquire_missing: bool = False,
    execute: bool = False,
    confirm_account_limits: bool = False,
    max_estimated_usd: str = "0",
):
    """Prepare, plan and review locally. Acquisition and paid execution require separate flags."""
    from .audio import source
    from .samples import intervals

    if execute and (not providers or not confirm_account_limits or annotations is not None):
        raise typer.BadParameter(
            "execution requires explicit providers, confirmed limits and a separate annotation step"
        )
    if providers is None:
        providers = "assemblyai,elevenlabs,deepgram"
    vendors(providers)
    plan(targets)
    for name in names(targets):
        try:
            intervals(name, mode, TARGETS[name].duration * 1000)
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from None
    if acquire_missing:
        for name in names(targets):
            try:
                source(name)
            except (Missing, FileNotFoundError):
                download(ctx, name)
    prepare(targets, mode)
    alignment(targets)
    costs(targets, mode, providers)
    if execute:
        try:
            run_trials(
                ctx, providers, targets, mode, execute, confirm_account_limits, max_estimated_usd
            )
        except typer.Exit:
            compare(targets, mode, providers, seed)
            raise
    compare(targets, mode, providers, seed, annotations)


@benchmark.command()
def highlights(
    targets: str = "judiciary",
    mode: str = "hearing",
    providers: str = "assemblyai,elevenlabs,deepgram",
    seed: int = 42,
    annotations: Path | None = None,
):
    """Build a self-contained excerpt review or score its saved flags offline."""
    from .comparison import dataset
    from .highlights import page, shortlist
    from .report import report
    from .targets import ROOT

    if len(names(targets)) != 1 or mode not in ("whole", "hearing"):
        raise typer.BadParameter("choose one whole archive or the Judiciary hearing")
    try:
        data = shortlist(dataset(ROOT, inputs(targets, mode), mode, vendors(providers), seed))
        if annotations is None:
            typer.echo(page(ROOT, data).resolve())
        else:
            dest = report(ROOT, data, json.loads(annotations.read_bytes()))
            for f in ("report.md", "report.json"):
                typer.echo((dest / f).resolve())
    except (
        Missing,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        subprocess.SubprocessError,
    ) as exc:
        raise typer.BadParameter(f"Check completed runs and annotations: {exc}") from None
