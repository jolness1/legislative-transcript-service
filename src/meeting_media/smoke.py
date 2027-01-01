"""Private API acceptance checks. Never print URLs, credentials or response bodies."""

import argparse
import os
from datetime import date
from time import monotonic

import httpx


def validate_base(base):
    url = httpx.URL(base)
    if (
        not url.host
        or url.userinfo
        or url.raw_path != b"/v1"
        or url.fragment
        or not (url.scheme == "https" or (url.scheme == "http" and url.host == "127.0.0.1"))
    ):
        raise ValueError("expected a private HTTPS base or loopback HTTP ending in /v1")
    return url


def check(condition):
    if not condition:
        raise RuntimeError("unexpected API result")


def run(client, token, day, *, demo=False):
    from .demo import ASSET, DAY, KEY

    def request(path, expected=200, *, auth=token, method="GET", tag=None, **query):
        headers = {"Authorization": "Bearer " + auth} if auth else {}
        if tag:
            headers["If-None-Match"] = tag
        start = monotonic()
        r = client.request(method, path, params=query, headers=headers)
        print(f"{method} {r.status_code} {monotonic() - start:.3f}s")
        check(r.status_code == expected)
        check("private" in r.headers["cache-control"] and r.headers["vary"] == "Authorization")
        return r

    day = DAY if demo else day
    request("meetings", 401, auth=None, date=day)
    request("meetings", 405, method="POST", date=day)
    response = request("meetings", date=day)
    tag = response.headers["etag"]
    request("meetings", 401, auth=token + "-invalid", tag=tag, date=day)
    check(not request("meetings", 304, tag=tag, date=day).content)
    meetings = response.json()["meetings"]
    print(f"meetings={len(meetings)}")
    base = f"recordings/{ASSET}"
    if not demo:
        check(request(base + "/analysis", 404).json()["error"] == "not_found")
        return
    check(request("meetings", date="2027-01-06").json()["meetings"] == [])
    check(request("meetings/" + KEY).json()["meetings"] == meetings)
    recording = meetings[0]["recordings"][0]
    check(recording["asset_uuid"] == ASSET and recording["state"] == "ready")
    revision = recording["revision"]
    nav = request(base + "/sections", revision=revision).json()
    path = base + "/transcript"
    whole = request(path, revision=revision).json()
    check(whole["public"] is False and all(s["name"] is None for s in whole["speakers"]))
    first = request(path, revision=revision, limit=2).json()
    last = request(path, revision=revision, limit=2, after=first["next_after"]).json()
    check(last["next_after"] is None and first["turns"] + last["turns"] == whole["turns"])
    hits = request("bills/3/12345").json()["occurrences"]
    check(len(hits) == 2 and hits[0]["id"] != hits[1]["id"])
    for hit in hits:
        check(hit["asset_uuid"] == ASSET and hit["revision"] == revision)
        check(hit["context_revision"] == nav["context_revision"])
        page = request(
            path, revision=revision, section=hit["id"], context_revision=nav["context_revision"]
        ).json()
        check(page["section"] == hit["id"] and page["turns"])
    print(f"turns={len(whole['turns'])} occurrences={len(hits)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true")
    mode.add_argument("--date", type=date.fromisoformat)
    args = parser.parse_args()
    try:
        base = validate_base(os.environ["TRANSCRIPT_API_BASE_URL"])
        token = os.environ["TRANSCRIPT_API_TOKEN"]
        check(token and token.isascii() and token.isprintable() and " " not in token)
        with httpx.Client(base_url=base, trust_env=False, timeout=10) as client:
            run(client, token, args.date, demo=args.demo)
    except (
        httpx.HTTPError,
        RuntimeError,
        KeyError,
        ValueError,
        IndexError,
        TypeError,
        httpx.InvalidURL,
    ):
        parser.exit(1, "Transcript smoke check failed. Check configuration and status codes.\n")


if __name__ == "__main__":
    main()
