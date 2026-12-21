import asyncio
import json
import subprocess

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
