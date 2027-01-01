import asyncio
import json
import os
import subprocess
from decimal import Decimal, InvalidOperation
from wsgiref.simple_server import make_server

import httpx
import typer

from .asr import plan
from .canonical import capture, now, prepared, promote, register, run_one, selection
from .ingest import Missing
from .store import connect

app = typer.Typer(no_args_is_help=True)


@app.command()
def prepare(ctx: typer.Context, assets: list[str]):
    """Download selected full archives only. No ASR provider requests."""
    s = ctx.obj
    if s.environment == "fixtures":
        raise typer.BadParameter("fixtures are offline")
    db = connect(s.root)
    failed = False
    for asset in dict.fromkeys(assets):
        try:
            m = selection(db, s, asset)
            with db:
                db.execute(
                    """INSERT INTO audio_work(asset,item,state,updated,attempts) VALUES(?,?,'capturing',?,1)
                  ON CONFLICT(asset) DO UPDATE SET attempts=attempts+1,updated=excluded.updated""",
                    (asset, m["item"], now()),
                )
            manifest = asyncio.run(capture(s, m, asset, typer.echo))
            typer.echo(f"{asset} prepared {register(db, s, asset, manifest)}")
        except (
            ValueError,
            Missing,
            OSError,
            KeyError,
            TypeError,
            httpx.HTTPError,
            subprocess.SubprocessError,
        ) as exc:
            failed = True
            with db:
                db.execute(
                    "UPDATE audio_work SET error=?,updated=? WHERE asset=?",
                    (type(exc).__name__, now(), asset),
                )
            typer.echo(f"{asset} acquisition unavailable ({type(exc).__name__})")
    if failed:
        raise typer.Exit(1)


@app.command()
def run(
    ctx: typer.Context,
    asset: str,
    execute: bool = False,
    confirm_account_limits: bool = False,
    max_estimated_usd: str = "0",
):
    """Default offline plan. A paid run requires an explicit budget and confirmation."""
    s = ctx.obj
    db = connect(s.root)
    try:
        source, _ = prepared(db, s, asset)
        info = plan(source, s.primary_asr)
        typer.echo(json.dumps(info | {"estimated_usd": info["estimated_micros"] / 1e6}))
        if execute:
            typer.echo(
                json.dumps(
                    run_one(db, s, asset, Decimal(max_estimated_usd), confirm_account_limits)
                )
            )
    except (ValueError, InvalidOperation, OSError) as exc:
        raise typer.BadParameter(str(exc)) from None


@app.command()
def recover(ctx: typer.Context, asset: str):
    """Verify and index an already completed full-archive job without submission."""
    try:
        typer.echo(promote(connect(ctx.obj.root), ctx.obj, asset))
    except (ValueError, OSError) as exc:
        raise typer.BadParameter(str(exc)) from None


def serve(ctx: typer.Context, port: int = typer.Option(8765, min=1, max=65535), demo: bool = False):
    """Local private API. Requires TRANSCRIPT_API_TOKEN. No discovery or processing."""
    from contextlib import ExitStack
    from pathlib import Path
    from tempfile import TemporaryDirectory

    from .api import application
    from .demo import example

    with ExitStack() as stack:
        settings = ctx.obj
        if demo:
            settings = example(
                Path(stack.enter_context(TemporaryDirectory())) / "demo", reviewed=True
            )
        try:
            handler = application(settings, os.getenv("TRANSCRIPT_API_TOKEN"))
        except ValueError as exc:
            raise typer.BadParameter(str(exc)) from None
        with make_server("127.0.0.1", port, handler) as server:
            typer.echo(f"Listening on http://127.0.0.1:{port}/v1")
            server.serve_forever()
