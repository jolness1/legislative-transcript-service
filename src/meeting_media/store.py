import hashlib
import json
import sqlite3
import time
from pathlib import Path

SCHEMA_VERSION = 5


def canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def connect(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(root / "media.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA foreign_keys=ON")
    version = db.execute("PRAGMA user_version").fetchone()[0]
    for migration in range(version + 1, SCHEMA_VERSION + 1):
        db.executescript(
            "BEGIN IMMEDIATE;"
            + Path(__file__).with_name(f"{migration:03}.sql").read_text()
            + "COMMIT;"
        )
    return db


class Queue:
    def __init__(self, db, limit=5, clock=time.time):
        self.db, self.limit, self.clock = db, limit, clock

    def add(self, kind, target, revision, params, priority=10):
        now = self.clock()
        data = canonical(params)
        self.db.execute(
            """INSERT OR IGNORE INTO jobs
        (type,target,input_revision,parameters_hash,parameters,priority,available_at,created,updated)
        VALUES(?,?,?,?,?,?,?,?,?)""",
            (kind, target, revision, digest(data.encode()), data, priority, now, now, now),
        )

    def claim(self, owner, lease=120):
        now = self.clock()
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute(
                """UPDATE jobs SET state=CASE WHEN attempts>=? THEN 'dead' ELSE 'queued' END,
            owner=NULL,expires=NULL,last_error='lease expired',updated=?
            WHERE state='running' AND expires<=?""",
                (self.limit, now, now),
            )
            return self.db.execute(
                """UPDATE jobs SET state='running',attempts=attempts+1,
            owner=?,expires=?,updated=? WHERE id=(SELECT id FROM jobs WHERE state='queued'
            AND available_at<=? ORDER BY priority DESC,id LIMIT 1) RETURNING *""",
                (owner, now + lease, now, now),
            ).fetchone()

    def update(self, job, fields, values):
        now = self.clock()
        with self.db:
            result = self.db.execute(
                f"""UPDATE jobs SET updated=?,{fields}
            WHERE id=? AND owner=? AND attempts=? AND state='running' AND expires>?""",
                (now, *values, job["id"], job["owner"], job["attempts"], now),
            )
            if not result.rowcount:
                raise RuntimeError("lease lost")

    def heartbeat(self, job, lease=120):
        self.update(job, "expires=?", [self.clock() + lease])

    def finish(self, job, error=None, retry_after=0):
        state = "done"
        if error:
            state = "dead" if job["attempts"] >= self.limit else "queued"
        delay = max(retry_after, min(3600, 2 ** job["attempts"])) if error else 0
        self.update(
            job,
            "state=?,owner=NULL,expires=NULL,last_error=?,available_at=?",
            [state, error, self.clock() + delay],
        )

    def retry(self, id):
        with self.db:
            return self.db.execute(
                """UPDATE jobs SET state='queued',attempts=0,available_at=?,updated=?
            WHERE id=? AND state IN ('queued','dead')""",
                (self.clock(), self.clock(), id),
            ).rowcount
