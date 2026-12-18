import re
from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from .store import canonical, digest

MOUNTAIN = ZoneInfo("America/Denver")
STREAM = "https://streaming-api.legmt.gov/api/media"
PUBLIC = "https://api-public.legmt.gov"
KINDS = {"standing": "standingCommittee", "nonstanding": "nonStandingCommittee"}
EXCLUDED = re.compile(r"\b(?:test|testing|sound[ -]?check|mpan)(?:\b|_)", re.IGNORECASE)


def uuid(value):
    try:
        result = UUID(value)
        return str(result) if result.int else None
    except (ValueError, AttributeError, TypeError):
        return None


def listing_date(title):
    match = re.search(r"\b\d{1,2}/\d{1,2}/\d{4}\b", title)
    if match:
        try:
            return datetime.strptime(match[0], "%m/%d/%Y").date()
        except ValueError:
            return None
    return None


def catalog(data):
    items = {}
    for group in data["featuredGroups"]:
        for row in group.get("items") or []:
            key = uuid(row.get("itemId"))
            if key and (row.get("contentDefinition") or {}).get("description") == "Meeting":
                items[key] = row
    return items


def schedule(db, settings, kind, row, session, observed, requested_day):
    committee = row[KINDS[kind]]
    details = committee["committeeDetails"]["committeeCode"]
    code = details["code"]
    raw = row["meetingTime"]
    local = datetime.fromisoformat(raw)
    local = local.astimezone(MOUNTAIN) if local.tzinfo else local.replace(tzinfo=MOUNTAIN)
    day = local.date()
    if day != requested_day:
        return None
    settings.check(day, session)
    legislature = committee.get("legislatureId")
    if kind == "nonstanding":
        if code not in settings.nonstanding_codes or legislature is None:
            return None
        scope = f"legislature-{legislature}"
        official = None
    else:
        if committee.get("sessionId", session) != session:
            return None
        scope = f"session-{session}"
        official = session
    mid = int(row["id"])
    key = f"mtleg:{kind}:{scope}:{mid}"
    title = details.get("name") or code
    status = str(row.get("status", "unknown")).lower()
    if EXCLUDED.search(title):
        status = "excluded"
    coverage = "historical" if session == 2 else "pre_session" if day.year == 2026 else "2027"
    db.execute(
        """INSERT INTO meetings VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
    ON CONFLICT(key) DO UPDATE SET status=excluded.status,day=excluded.day,
    scheduled_raw=excluded.scheduled_raw,scheduled_utc=excluded.scheduled_utc,
    code=excluded.code,title=excluded.title,observed=excluded.observed
    WHERE excluded.observed>=meetings.observed""",
        (
            key,
            kind,
            mid,
            official,
            legislature,
            coverage,
            code,
            title,
            raw,
            local.astimezone(UTC).isoformat(),
            day.isoformat(),
            status,
            observed,
        ),
    )
    return key


def link(db, row, observed):
    asset = uuid(row.get("nomadAssetUuid"))
    if not asset:
        return None
    for kind, field in KINDS.items():
        mid = row.get(field + "MeetingId")
        if mid is None:
            continue
        meetings = db.execute(
            "SELECT * FROM meetings WHERE kind=? AND meeting_id=?", (kind, mid)
        ).fetchall()
        if len(meetings) != 1:
            return None
        meeting = meetings[0]
        db.execute("INSERT OR IGNORE INTO media_assets VALUES(?)", (asset,))
        db.execute(
            "INSERT OR IGNORE INTO meeting_asset_links VALUES(?,?,?,?)",
            (meeting["key"], row["id"], asset, observed),
        )
        if meeting["status"] not in ("canceled", "cancelled", "excluded"):
            return asset
    return None


def observe_item(db, row, observed):
    item = uuid(row["itemId"])
    title = row["title"]
    video = row.get("video")
    if (
        not item
        or not isinstance(title, str)
        or not title
        or (video is not None and not isinstance(video, dict))
    ):
        raise ValueError("invalid item")
    previous = db.execute("SELECT * FROM stream_items WHERE id=?", (item,)).fetchone()
    if previous and previous["observed"] > observed:
        return item, "stale"
    video = video or {}
    asset = uuid(video.get("assetId"))
    end = previous["end_candidate"] if previous else None
    if EXCLUDED.search(title):
        state = "excluded"
    elif video.get("liveOutputStatus") == 1 and video.get("fullHlsUrl"):
        state = "live"
        end = None
    elif asset:
        # A URL is only a candidate. Caption availability is checked in a later stage.
        state = (
            "archive_listed"
            if video.get("fullHlsUrl") or row.get("subtitles")
            else "archive_pending"
        )
    elif row.get("video") is None and previous and previous["state"] in ("live", "end_candidate"):
        state = "end_candidate"
        end = end or observed
    elif row.get("video") is not None or (previous and previous["asset"]):
        state = "needs_review"
    else:
        state = "scheduled"
    day = listing_date(title)
    code = (row.get("committee") or {}).get("description")
    db.execute(
        """INSERT INTO stream_items VALUES(?,?,?,?,?,?,?,?,?)
    ON CONFLICT(id) DO UPDATE SET slug=coalesce(excluded.slug,stream_items.slug),
    title=excluded.title,code=coalesce(excluded.code,stream_items.code),
    day=coalesce(excluded.day,stream_items.day),state=excluded.state,observed=excluded.observed,
    end_candidate=excluded.end_candidate,asset=coalesce(excluded.asset,stream_items.asset)""",
        (
            item,
            row.get("slug"),
            title,
            code,
            day.isoformat() if day else None,
            state,
            observed,
            end,
            asset,
        ),
    )
    if asset:
        db.execute("INSERT OR IGNORE INTO media_assets VALUES(?)", (asset,))
        db.execute("INSERT OR IGNORE INTO item_assets VALUES(?,?,?)", (item, asset, observed))
    return item, state


def reconcile(db):
    # Keep weak matches separate from verified asset joins, including ambiguous cases.
    db.execute("DELETE FROM candidates")
    db.execute("""INSERT INTO candidates SELECT i.id,m.key FROM stream_items i JOIN meetings m
    ON i.code=m.code AND i.day=m.day WHERE i.state!='excluded'
    AND m.status NOT IN ('excluded','canceled','cancelled')
    AND NOT EXISTS (SELECT 1 FROM item_assets a JOIN meeting_asset_links l USING(asset)
    WHERE a.item=i.id)""")


def record(db, root, observed, method, url, body, status, data, outcome, target=None, state=None):
    blob = canonical(data).encode()
    key = digest(blob)
    folder = root / "blobs"
    folder.mkdir(exist_ok=True)
    path = folder / key
    if not path.exists():
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(blob)
        tmp.replace(path)
    db.execute(
        """INSERT OR IGNORE INTO source_observations
    (observed,method,url,body,status,hash,outcome,target,state) VALUES(?,?,?,?,?,?,?,?,?)""",
        (observed, method, url, canonical(body), status, key, outcome, target, state),
    )
