# Transcript service rollout for Capitol Tracker

The first milestone is a private, repeatable read from the deployed Tracker consumer. Given a Montana date or an official bill ID, it can retrieve an anonymous transcript with stable turn IDs, official sections and recording timestamps. A successful deployment with an empty database proves connectivity only.

This repository owns the API, production state, media processing, evidence, editorial decisions and recovery. Send [cap-tracker-plan.md](cap-tracker-plan.md) to the Tracker team. They own the consuming code, legislative IDs and reference export. Keep [TODO.md](TODO.md) for the broader work backlog.

## Recommended AWS layout

Keep Tracker's existing static site on S3 and CloudFront. [S3 website hosting](https://docs.aws.amazon.com/AmazonS3/latest/userguide/WebsiteHosting.html) serves static files. The API needs Python, authenticated request handling and local SQLite access. Publishing transcript JSON with the site would bypass withdrawal and expose private data.

Plan on **one Linux Lightsail instance in us-west-2** alongside Tracker for the 2027 session, starting with a private read pilot. Deploy the API and a separately versioned, Tracker-owned ingestion command under different OS users. The command runs on demand on the same machine, independent of the Astro build. Give it access to the API token only, with no access to the service state or vendor keys.

| Decision | Initial choice |
| --- | --- |
| Address | Bind production WSGI to 127.0.0.1 port 8765. Set the consumer's `TRANSCRIPT_API_BASE_URL=http://127.0.0.1:8765/v1`. No domain purchase or public route needed. |
| Compute | [Lightsail Linux IPv4 bundle](https://aws.amazon.com/lightsail/pricing/) at $12/month for 2 vCPUs, 2 GB RAM and 60 GB SSD. Validate with realistic reads before committing to this size. |
| Storage | Persistent local filesystem for the entire production state. Budget separately for encrypted backups, growth, transfer overages and any approved transcription. |
| Exposure | Deny public application ingress on IPv4 and IPv6. Restrict administrative access. Keep the bearer even on loopback. |
| Availability | A single host can go offline during maintenance. Tracker's site must continue independently. Recover from tested backups. |

This estimate covers the read pilot. Measure peak RAM, sustained CPU, archive bytes per hearing hour, temporary working space and retention before processing real volume. Start with one writer and bounded reads. If RAM is the constraint, the [4 GB bundle](https://aws.amazon.com/lightsail/pricing/) is $24/month. If storage growth, instance roles or private VPC connectivity dominate, price EC2 with [gp3 EBS](https://aws.amazon.com/ebs/pricing/) in the existing VPC before expanding. Avoid a dedicated load balancer or managed database for the initial local connection.

Confirm the Tracker team can ship a standalone consumer to that host before provisioning. If they need a separate runtime, choose the private network path first. Use a private DNS name under an owned zone, trusted HTTPS, restricted ingress from Tracker and the same configurable base ending in `/v1`. Never send the bearer to a public site URL or over off-host HTTP. No public transcript hostname is proposed.

## 1. Finish locally

Local acceptance passed with Tracker client 1.0.0. See the [runbook and benchmark](docs/production.md) for repeatable checks. Linux mount enforcement, service account permissions and live data still need host verification.

- [x] Freeze the initial route set with Tracker using [the guide](docs/capitol-tracker.md) and [OpenAPI](docs/openapi.json). Share a matching contract revision and the demo command. Anonymous display is sufficient. No new display schema needed.
- [x] Add a locked production WSGI server dependency, application entry point and service definition. Load `config/production.toml` explicitly and call `meeting_media.api.application(settings, token)`. Fail closed on missing secrets, missing state or wrong environment. Keep CLI `serve --demo` for local testing.
- [x] Restrict the deployed application to GET meeting, recording transcript, sections and bill routes. The current dispatcher also registers analysis. Exclude it explicitly and test with valid credentials against a fixture that has analysis. An empty database returning no brief does not prove route isolation.
- [ ] Verify the systemd unit on Linux with a fixed working directory. Settings resolve `.state/production` relative to it. Mount persistent storage there outside replaceable releases. Test an upgrade and restart with disposable data. Fail startup if the mount is missing. Give the API only the filesystem access needed for read-only SQLite including WAL access. Run migrations and writes separately.
- [x] Package a repeatable smoke test that accepts a configurable base and reads the bearer from the environment. Exercise auth, empty dates, meeting lookup, sections, repeated bill occurrences, pinned pagination, ETags, withdrawal and context changes. Test private cache isolation. Log statuses, counts and timings only.
- [x] Run Tracker's client against `uv run --locked meeting-media serve --demo` with a temporary shared token. Confirm session 3 bill 12345 returns both occurrences. Compare paged and whole-recording turn IDs. Exercise invalidation with synthetic state changes in tests.
- [x] Measure latency, memory and disk use with a long synthetic recording and two simultaneous readers. Compare page sizes and full reads. Check repeated parsing and bill lookup cost before adding caches. Record results for comparison on AWS.
- [x] Rehearse backup and restore on synthetic state. Prepare a deployment runbook with service restart, token rotation, rollback and disk alerts. Keep real inputs, credentials and reports out of git.

Run the repository checks before release. Regenerate OpenAPI if the API changes.

```sh
uv run --locked pytest -q
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
uv run --locked mypy src --check-untyped-defs
git diff --check
```

**Ready to deploy when** both teams can repeat the fictional bill and meeting reads offline, the production wrapper passes route tests and a restored instance serves identical pinned content.

## 2. Deploy both projects

1. Confirm runtime placement, AWS account, region, backup owner, retention and spending alerts. Provision the host, firewall, persistent state and restricted service users. Monitor disk headroom, memory, latency, errors and backup age.
2. Install the locked release and required media tools for authorized processing. Deliver a fresh production `TRANSCRIPT_API_TOKEN` through protected runtime secrets to the API and Tracker consumer. Exclude secrets from builds, logs, shell history and URLs.
3. Verify the state mount. Back up any existing production state before migration. From the fixed service working directory run `uv run --locked meeting-media --config config/production.toml status` twice. Confirm the expected database and schema. Never seed from development, HB 121, benchmarks or demo files.
4. Start WSGI under supervision. Deploy the Tracker command independently with ingestion disabled by default. Tracker's site deployment should succeed with the service offline.
5. For consistent backups, pause writers, use SQLite online backup for each database including `media.sqlite` and `asr/jobs.sqlite` when present, and preserve matching blobs, recordings, ASR files, reference snapshots and decisions. Encrypt and retain a copy off-host, for example in private S3 with restricted access. Verify restoration in isolation before relying on it. Reconcile vendor job history before resuming writes after recovery.

## 3. Live acceptance

| Check from the deployed consumer | Pass condition |
| --- | --- |
| Access | Missing or wrong token gives 401, authenticated POST to a read route gives 405, analysis is blocked and the API has no public listener. |
| Connectivity | Authenticated date lookup gives 200, including an empty list. Repeating with the ETag gives a bodyless 304. |
| Real data | Use an eligible production recording already cleared for private testing. If none exists, record this check as pending. Arrange metadata discovery, official marker refresh, audio preparation and separately budgeted ASR approval before creating one. Reads never start jobs. |
| Correctness | Compare Tracker's ordered turns, timestamps, revision pins, section edges and bill associations with the service and official recording. Verify a full recording is available when bounds are unknown. |
| Durability | Restart the service and consumer, then repeat the pinned reads. Compare latency and resource use with local results. Check public site artifacts and logs for leakage. |
| Failure recovery | Exercise corrections, withdrawal and rollback on isolated deployed test state. Confirm the client drops invalid data. Leave production editorial decisions untouched. |

On failure, disable the consumer, revoke any exposed token and keep the site running. Roll back to the last schema-compatible application release. If recovery requires a database restore, pause writers and reconcile newer withdrawals, decisions and paid jobs before reopening access.

## When Tracker archives the 2027 session

Plan for the archived site to run entirely from Tracker’s S3 and CloudFront deployment. Decide the archive contents and file format at closeout. This requires no export work for the initial integration.

1. Agree with Tracker and editors on what can remain public, how to handle later corrections and what to retain privately. Current v1 responses are private. If nothing is cleared, archive the site without transcript data.
2. Pin the final approved revisions and exclusions. Give Tracker only the approved material for a static export. Keep the service databases, evidence, review history and credentials out of the site bucket.
3. Verify the archived site with the API offline. Confirm the private backup is restorable and no other workflows depend on the host before retiring or repurposing Lightsail.

## Independent follow-up work

- Tracker's existing staging export can supply a private file mirror of `reference/v1/sessions/3/`. Confirm the real delivery path after deployment. Validate hashes, scope, coverage, freshness and last-good fallback in development. Remote HTTPS imports use a separate `TRACKER_REFERENCE_TOKEN`. Never forward the transcript bearer.
- After sign-off, enable 20-minute manifest checks, daily roster revalidation and coalesced missing-bill refreshes. Keep historical snapshots pinned and the read path offline. See [speaker review](docs/speaker-attribution.md).
- Validate legislator attribution on an independently reviewed ordinary hearing before expanding use. Reviewed names, analysis, automatic scheduling, paid jobs and public release each remain separate decisions.
