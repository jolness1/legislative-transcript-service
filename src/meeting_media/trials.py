"""A paid request can only follow a durable, unique, committed reservation."""

import os
import sqlite3
import time
from decimal import Decimal

import httpx

from .asr import PROVIDERS, normalize, plan
from .audio import sha
from .captions import stamp
from .ingest import write
from .store import canonical, digest


def connect_trials(root):
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "jobs.sqlite", timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("""CREATE TABLE IF NOT EXISTS trials(
      job TEXT PRIMARY KEY, request TEXT NOT NULL, state TEXT NOT NULL, remote TEXT,
      created REAL, updated REAL, processing REAL, upload_seconds REAL, submit_seconds REAL, acknowledged REAL,
      poll_retries INTEGER DEFAULT 0, normalized_seconds REAL, completed REAL,
      raw_hash TEXT, actual_usd TEXT, detail TEXT)""")
    return db


def change(db, job, state, **fields):
    values = {"updated": time.time(), "state": state} | fields
    with db:
        db.execute(
            "UPDATE trials SET " + ",".join(k + "=?" for k in values) + " WHERE job=?",
            (*values.values(), job),
        )


def lookup(db, job):
    return db.execute("SELECT * FROM trials WHERE job=?", (job,)).fetchone()


def reserve(db, info):
    now = time.time()
    with db:
        return db.execute(
            """INSERT OR IGNORE INTO trials(job,request,state,created,updated)
                VALUES(?,?,'uncertain',?,?)""",
            (info["job"], canonical(info), now, now),
        ).rowcount


def save(db, folder, info, response):
    job = info["job"]
    raw = response.content
    h = digest(raw)
    write(folder / (h + ".json"), raw)
    change(db, job, "partial", raw_hash=h, completed=time.time())
    normalize_saved(db, folder, info)


def normalize_saved(db, folder, info):
    """Recover a partial local result without submitting or changing receipt time."""
    job = info["job"]
    row = lookup(db, job)
    if row["state"] != "partial" or row["request"] != canonical(info):
        raise ValueError("expected matching partial job")
    h = row["raw_hash"]
    raw = (folder / (h + ".json")).read_bytes()
    if digest(raw) != h:
        raise ValueError("provider evidence checksum mismatch")
    start = time.monotonic()
    try:
        result = normalize(info, raw)
    except (LookupError, TypeError, ValueError, OverflowError, AttributeError):
        return
    result["raw_hash"] = h
    result["provider_id"] = lookup(db, job)["remote"]
    lines = []
    vtt = ["WEBVTT\n"]
    for t in result["turns"]:
        who = t["cluster"].rsplit(":", 1)[-1] if t["cluster"] else "?"
        text = f"[{who}] {t['text']}"
        lines.append(stamp(t["start_ms"]) + " " + text)
        vtt.append(f"{stamp(t['start_ms'])} --> {stamp(t['end_ms'])}\n{text}\n")
    write(folder / "review.txt", "\n".join(lines).encode())
    write(folder / "review.vtt", "\n".join(vtt).encode())
    write(folder / "normalized.json", canonical(result).encode())
    change(db, job, "complete", normalized_seconds=time.monotonic() - start)


def poll(db, folder, info, http, key, remote, deadline):
    job = info["job"]
    adapter = PROVIDERS[info["provider"]].adapter
    while time.monotonic() < deadline:
        delay = 3
        try:
            response = adapter.poll(http, key, remote)
            if response.status_code == 200:
                status = response.json()["status"]
                if status == "completed":
                    save(db, folder, info, response)
                    return
                if status == "error":
                    change(db, job, "failed", detail="provider error")
                    return
                if status not in ("queued", "processing"):
                    return
                if status == "processing" and not lookup(db, job)["processing"]:
                    change(db, job, "pending", processing=time.time())
            elif response.status_code < 500 and response.status_code != 429:
                return
            else:
                from .client import retry_delay

                delay = max(delay, retry_delay(response.headers.get("retry-after", "")))
                raise httpx.ReadError("poll")
        except (ValueError, LookupError, TypeError, httpx.HTTPError):
            retries = lookup(db, job)["poll_retries"] + 1
            change(db, job, "pending", poll_retries=retries)
            delay = max(delay, min(60, 2 ** min(6, retries)))
        if time.monotonic() + delay >= deadline:
            break
        time.sleep(delay)


def trial(db, root, http, audio, info, key, poll_seconds):
    job = info["job"]
    name = info["provider"]
    adapter = PROVIDERS[name].adapter
    folder = root / "runs" / job
    if reserve(db, info):
        started = time.monotonic()
        try:
            upload = adapter.upload(http, key, audio)
            change(
                db, job, "uncertain", upload_seconds=time.monotonic() - started if upload else None
            )
            submitted = time.monotonic()
            response = adapter.submit(http, key, audio, upload, info["options"])
            elapsed = time.monotonic() - submitted
            if response.status_code not in (200, 201, 202):
                state = (
                    "failed"
                    if response.status_code in (400, 401, 402, 403, 413, 422, 429)
                    else "uncertain"
                )
                change(
                    db, job, state, detail=f"HTTP {response.status_code}", submit_seconds=elapsed
                )
                return
            data = response.json()
            if name == "assemblyai":
                remote = data["id"]
                if not isinstance(remote, str) or not remote:
                    return
                change(
                    db,
                    job,
                    "pending",
                    remote=remote,
                    acknowledged=time.time(),
                    submit_seconds=elapsed,
                )
            else:
                remote = (
                    data.get("metadata", {}).get("request_id")
                    or data.get("transcription_id")
                    or response.headers.get("request-id")
                )
                change(db, job, "uncertain", remote=remote, submit_seconds=elapsed)
                save(db, folder, info, response)
        except (httpx.HTTPError, LookupError, ValueError, TypeError, AttributeError, OSError):
            # State already committed; never reissue an unacknowledged POST.
            return
    row = lookup(db, job)
    if row["state"] == "pending" and row["remote"]:
        poll(db, folder, info, http, key, row["remote"], time.monotonic() + poll_seconds)


def total(infos):
    return Decimal(sum(i["estimated_micros"] for i in infos)) / 1000000


def execute(
    root,
    inputs,
    providers,
    *,
    execute=False,
    confirmed=False,
    budget=None,
    transport=None,
    poll_seconds=1800,
    before_trial=None,
):
    if not inputs or not providers or not set(providers) <= PROVIDERS.keys():
        raise ValueError("explicit provider and sample allowlists required")
    pairs = [(a, plan(a, n)) for a in inputs for n in providers]
    infos = [i for _, i in pairs]
    if (
        not execute
        or not confirmed
        or budget is None
        or not budget.is_finite()
        or budget <= 0
        or total(infos) > budget
    ):
        raise ValueError(
            "execution requires confirmed limits and sufficient aggregate estimate budget"
        )
    keys = {n: os.environ.get(n.upper() + "_API_KEY") for n in providers}
    if not all(keys.values()):
        raise ValueError("missing provider credentials")
    for a in inputs:
        if sha(a.path) != a.audio_hash:
            raise ValueError("input hash mismatch")
    db = connect_trials(root)
    try:
        with httpx.Client(
            transport=transport,
            trust_env=False,
            timeout=httpx.Timeout(900, connect=20),
            follow_redirects=False,
        ) as http:
            for audio, info in pairs:
                if before_trial:
                    before_trial(info)
                trial(db, root, http, audio, info, keys[info["provider"]], poll_seconds)
                state = lookup(db, info["job"])["state"]
                if state in ("uncertain", "failed", "partial"):
                    break
        return [
            dict(r) if (r := lookup(db, i["job"])) else {"job": i["job"], "state": "not_started"}
            for i in infos
        ]
    finally:
        db.close()
