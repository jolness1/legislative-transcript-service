"""Authenticated, private, read-only WSGI service. No acquisition code on the read path."""

import hmac
import json
import re
import sqlite3
from contextlib import closing
from datetime import date
from http import HTTPStatus
from urllib.parse import parse_qsl

from . import analysis, tracker
from .store import digest
from .tracker import Problem


def dispatch(db, settings, path, query):
    try:
        pairs = parse_qsl(query, keep_blank_values=True, strict_parsing=True, max_num_fields=8)
    except ValueError:
        raise Problem(400, "invalid_query") from None
    q = dict(pairs)
    if len(q) != len(pairs) or any(not v for v in q.values()):
        raise Problem(400, "invalid_query")
    if path == "/v1/meetings":
        if set(q) != {"date"}:
            raise Problem(400, "date_required")
        try:
            if date.fromisoformat(q["date"]).isoformat() != q["date"]:
                raise ValueError
        except ValueError:
            raise Problem(400, "invalid_date") from None
        return tracker.meetings(db, settings, day=q["date"])
    if m := re.fullmatch(r"/v1/meetings/([\w:-]+)", path):
        if q:
            raise Problem(400, "invalid_query")
        return tracker.meetings(db, settings, key=m[1])
    if m := re.fullmatch(r"/v1/bills/([1-9][0-9]{0,9})/([1-9][0-9]{0,9})", path):
        if q:
            raise Problem(400, "invalid_query")
        return tracker.bill_sections(db, settings, int(m[1]), int(m[2]))
    if m := re.fullmatch(r"/v1/recordings/([^/]+)/(transcript|sections|analysis)", path):
        asset = m[1]
        for k in ("revision", "context_revision", "attribution_revision"):
            if k in q and not re.fullmatch("[a-f0-9]{64}", q[k]):
                raise Problem(400, "invalid_revision")
        if m[2] == "analysis":
            if settings.environment == "production":
                raise Problem(404, "not_found")
            if q.keys() - {"revision", "section", "analysis_revision", "context_revision"}:
                raise Problem(400, "invalid_query")
            if "analysis_revision" in q and not re.fullmatch(
                "[a-f0-9]{64}", q["analysis_revision"]
            ):
                raise Problem(400, "invalid_revision")
            if ("section" in q and "context_revision" not in q) or (q and "revision" not in q):
                raise Problem(400, "pin_revisions")
            return analysis.read(
                db,
                settings,
                asset,
                q.get("revision"),
                q.get("section"),
                q.get("context_revision"),
                q.get("analysis_revision"),
            )
        if m[2] == "sections":
            if q.keys() - {"revision"}:
                raise Problem(400, "invalid_query")
            key, _, rev, doc = tracker.load(db, settings, asset, q.get("revision"))
            return tracker.navigation(db, key, asset, rev, doc)
        if q.keys() - {
            "revision",
            "format",
            "limit",
            "after",
            "section",
            "context_revision",
            "attribution",
            "attribution_revision",
        } or q.get("format", "display") not in ("display", "compact"):
            raise Problem(400, "invalid_query")
        if (
            q.get("attribution") not in (None, "reviewed")
            or ("attribution_revision" in q and "attribution" not in q)
            or ("attribution" in q and q.get("format") == "compact")
        ):
            raise Problem(400, "invalid_query")
        for k in ("limit", "after"):
            if k in q and not re.fullmatch("[1-9][0-9]{0,8}", q[k]):
                raise Problem(400, "invalid_page")
        if int(q.get("limit", "1")) > 500:
            raise Problem(400, "invalid_page")
        return tracker.transcript(
            db,
            settings,
            asset,
            revision=q.get("revision"),
            format=q.get("format", "display"),
            section=q.get("section"),
            attribution=q.get("attribution"),
            attribution_revision=q.get("attribution_revision"),
            context_revision=q.get("context_revision"),
            after=int(q.get("after", "0")),
            limit=int(q["limit"]) if "limit" in q else None,
        )
    raise Problem(404, "not_found")


def application(settings, token):
    if not token or not token.isascii() or not token.strip():
        raise ValueError("set TRANSCRIPT_API_TOKEN")
    uri = (settings.root / "media.sqlite").resolve().as_uri() + "?mode=ro"

    def read(env):
        if not hmac.compare_digest(
            env.get("HTTP_AUTHORIZATION", "").encode(), ("Bearer " + token).encode()
        ):
            raise Problem(401, "unauthorized")
        if env["REQUEST_METHOD"] != "GET":
            raise Problem(405, "read_only")
        with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            result = dispatch(db, settings, env["PATH_INFO"], env.get("QUERY_STRING", ""))
            return result.model_dump_json().encode()

    def serve(env, start_response):
        headers = [("Cache-Control", "private, no-cache"), ("Vary", "Authorization")]
        try:
            body = read(env)
            etag = '"' + digest(body) + '"'
            headers.append(("ETag", etag))
            tags = env.get("HTTP_IF_NONE_MATCH", "").split(",")
            if any(t.strip().removeprefix("W/") in ("*", etag) for t in tags):
                start_response("304 Not Modified", headers)
                return []
            status = 200
        except Problem as exc:
            status = exc.status
            body = json.dumps({"error": exc.code}).encode()
            if status == 401:
                headers.append(("WWW-Authenticate", "Bearer"))
            if status == 405:
                headers.append(("Allow", "GET"))
        except (sqlite3.Error, ValueError, KeyError, TypeError, OSError):
            status = 503
            body = b'{"error":"unavailable"}'
        headers.extend(
            [
                ("Content-Type", "application/json; charset=utf-8"),
                ("Content-Length", str(len(body))),
            ]
        )
        start_response(f"{status} {HTTPStatus(status).phrase}", headers)
        return [body]

    return serve
