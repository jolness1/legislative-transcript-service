import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import httpx
import pytest

from meeting_media import api, demo, smoke, store
from meeting_media.production import create_app

ROOT = Path(".state/production")
TOKEN = "fictional-token"


@pytest.fixture
def working_directory(tmp_path, monkeypatch):
    shutil.copytree("config", tmp_path / "config")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TRANSCRIPT_API_TOKEN", TOKEN)
    ROOT.parent.mkdir()


def client(app):
    return httpx.Client(
        transport=httpx.WSGITransport(app=app),
        base_url="http://127.0.0.1:8765/v1",
    )


def test_startup_never_migrates(working_directory, monkeypatch):
    with pytest.raises(RuntimeError, match="missing"):
        create_app()
    assert not ROOT.exists()
    with closing(store.connect(ROOT)) as db:
        db.execute("PRAGMA user_version=4")
        with pytest.raises(RuntimeError, match="schema"):
            create_app()
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
    monkeypatch.delenv("TRANSCRIPT_API_TOKEN")
    with pytest.raises(RuntimeError, match="TOKEN"):
        create_app()
    shutil.copyfile("config/development.toml", "config/production.toml")
    with pytest.raises(RuntimeError, match="configuration"):
        create_app()


def test_deployed_routes_and_smoke(working_directory, capsys):
    s = demo.example(ROOT, reviewed=True)
    headers = {"Authorization": "Bearer " + TOKEN}
    with client(api.application(s, TOKEN)) as local:
        assert local.get(f"recordings/{demo.ASSET}/analysis", headers=headers).status_code == 200
    with client(create_app()) as deployed:
        smoke.run(deployed, TOKEN, demo.DAY)
        smoke.run(deployed, TOKEN, None, demo=True)
        output = capsys.readouterr().out
        assert TOKEN not in output and demo.ASSET not in output and "Opening." not in output
        deployed.headers.update(headers)
        path = f"recordings/{demo.ASSET}/transcript"
        hit = deployed.get("bills/3/12345").json()["occurrences"][0]
        params = {
            "revision": hit["revision"],
            "section": hit["id"],
            "context_revision": hit["context_revision"],
        }
        tag = deployed.get(path, params=params).headers["etag"]
        with closing(store.connect(ROOT)) as db:
            demo.reconcile(db, s, third=42)
            stale = deployed.get(path, params=params, headers={"If-None-Match": tag})
            assert stale.status_code == 409 and stale.json()["error"] == "context_changed"
            with db:
                db.execute("UPDATE meetings SET status='cancelled'")
            assert (
                deployed.get(path, params=params, headers={"If-None-Match": tag}).status_code == 404
            )


def test_restore_and_restart(working_directory):
    demo.example(ROOT)

    def pinned_read():
        with client(create_app()) as reader:
            reader.headers["Authorization"] = "Bearer " + TOKEN
            hit = reader.get("bills/3/12345").json()["occurrences"][0]
            r = reader.get(
                f"recordings/{demo.ASSET}/transcript", params={"revision": hit["revision"]}
            )
            assert r.status_code == 200
            return r.content, r.headers["etag"]

    expected = pinned_read()
    backup = Path("backup")
    shutil.copytree(ROOT, backup, ignore=shutil.ignore_patterns("*.sqlite", "*.sqlite-*"))
    for path in ROOT.rglob("*.sqlite"):
        with (
            closing(sqlite3.connect(path)) as src,
            closing(sqlite3.connect(backup / path.relative_to(ROOT))) as dst,
        ):
            src.backup(dst)
            assert dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    ROOT.rename("original")
    backup.rename(ROOT)
    assert (ROOT / "asr/jobs.sqlite").is_file()
    assert pinned_read() == expected


@pytest.mark.parametrize(
    "url",
    [
        "http://example.org/v1",
        "https://token@host/v1",
        "https://host/v1?secret",
        "http://127.0.0.1/v1/other",
    ],
)
def test_smoke_rejects_unsafe_base(url):
    with pytest.raises(ValueError):
        smoke.validate_base(url)
