"""Opt-in check with a trusted local Capitol Tracker checkout, using synthetic state only."""

import argparse
import runpy
import secrets
import shutil
import tempfile
from pathlib import Path

from rehearse import server

from meeting_media import demo


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tracker", type=Path)
    tracker = parser.parse_args().tracker.resolve()
    acceptance = runpy.run_path(str(tracker / "tests/integration/transcript_demo.py"))
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        cli = folder / "transcripts.pyz"
        acceptance["package"](cli)
        with acceptance["demo"](Path.cwd(), folder) as env:
            acceptance["check"](env, cli)
        (folder / "config").mkdir()
        shutil.copyfile("config/production.toml", folder / "config/production.toml")
        (folder / ".state").mkdir()
        demo.example(folder / ".state/production", reviewed=True)
        for _ in range(2):
            token = secrets.token_hex(32)
            with server(folder, token) as client:
                acceptance["check"](
                    {
                        "TRANSCRIPT_API_TOKEN": token,
                        "TRANSCRIPT_API_BASE_URL": str(client.base_url).rstrip("/"),
                    },
                    cli,
                )


if __name__ == "__main__":
    main()
