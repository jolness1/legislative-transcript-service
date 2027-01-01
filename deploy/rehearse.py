"""Local, disposable two-worker Gunicorn smoke and read benchmark."""

import json
import os
import resource
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path
from statistics import median

import httpx

from meeting_media import demo, smoke, store


def extend_recording(root):
    # Only the disposable API projection is under test. No provider or media jobs.
    with closing(store.connect(root)) as db, db:
        row = db.execute("SELECT * FROM asr_revisions").fetchone()
        doc = json.loads(row["document"])
        doc["audio"]["duration_ms"] = 10800000
        doc["turns"] = [
            dict(
                doc["turns"][0],
                id=i + 1,
                start_ms=i * 6000,
                end_ms=i * 6000 + 5000,
                first_word=i * 8,
                word_count=8,
                text="The committee will consider the following amendment today.",
            )
            for i in range(1800)
        ]
        raw = store.canonical(doc)
        rev = store.digest(raw.encode())
        db.execute(
            "INSERT INTO asr_revisions VALUES(?,?,?,?,?)",
            (demo.ASSET, rev, row["manifest_revision"], row["job"], raw),
        )
        db.execute("UPDATE canonical_heads SET revision=?", (rev,))
        return rev


@contextmanager
def server(directory, token):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {"PATH": os.environ["PATH"], "TRANSCRIPT_API_TOKEN": token}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "gunicorn",
            "--no-control-socket",
            "--workers",
            "2",
            "--bind",
            f"127.0.0.1:{port}",
            "meeting_media.production:create_app()",
        ],
        cwd=directory,
        env=env,
    )
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}/v1", trust_env=False) as client:
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError("Gunicorn failed")
                try:
                    if client.get("meetings").status_code == 401:
                        break
                except httpx.ConnectError:
                    pass
                time.sleep(0.05)
            else:
                raise RuntimeError("startup timed out")
            yield client
    finally:
        proc.terminate()
        proc.wait(timeout=40)


def main():
    token = secrets.token_hex(32)
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        (directory / "config").mkdir()
        shutil.copyfile("config/production.toml", directory / "config/production.toml")
        root = directory / ".state/production"
        root.parent.mkdir()
        demo.example(root, reviewed=True)
        with server(directory, token) as client:
            smoke.run(client, token, demo.DAY)
            smoke.run(client, token, None, demo=True)
        rev = extend_recording(root)
        print("state_bytes", sum(p.stat().st_size for p in root.rglob("*") if p.is_file()))
        with server(directory, token) as client, ThreadPoolExecutor(max_workers=2) as pool:
            client.headers["Authorization"] = "Bearer " + token

            def read(limit):
                start = time.monotonic()
                if limit == -1:
                    r = client.get("bills/3/12345")
                    r.raise_for_status()
                    smoke.check(len(r.json()["occurrences"]) == 2)
                else:
                    query = {"revision": rev}
                    if limit:
                        query["limit"] = str(limit)
                    ids = []
                    while True:
                        r = client.get(f"recordings/{demo.ASSET}/transcript", params=query)
                        r.raise_for_status()
                        page = r.json()
                        ids.extend(t["id"] for t in page["turns"])
                        if page["next_after"] is None:
                            break
                        query["after"] = str(page["next_after"])
                    smoke.check(ids == list(range(1, 1801)))
                return time.monotonic() - start

            for limit in (100, 500, 0, -1):
                times = list(pool.map(read, [limit] * 6))
                print(
                    f"limit={limit} median_ms={median(times) * 1000:.1f} max_ms={max(times) * 1000:.1f}"
                )
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        print(
            "child_peak_rss_mib",
            round(usage.ru_maxrss / (1024**2 if sys.platform == "darwin" else 1024), 1),
        )


if __name__ == "__main__":
    main()
