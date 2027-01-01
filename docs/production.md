# Private transcript API operations

The service runs on loopback. Tracker's private command runs on the same host under a separate account. This runbook assumes Linux with systemd and a local filesystem. Never start the demo on the production host or move its state into service.

## Rehearse before deployment

From the service checkout with the locked virtual environment installed, run the following on a machine with loopback access. The second script executes code from a trusted Tracker checkout and uses its integration test helpers.

```sh
uv sync --locked
uv run --locked python deploy/rehearse.py
uv run --locked python -B deploy/check_tracker.py ../27-cap-tracker-and-interface/capitol-tracker-2027
uv run --locked pytest -q tests/test_production.py tests/test_tracker.py
```

Both scripts generate temporary credentials and synthetic databases. The first exercises Gunicorn, then tests a synthetic three-hour transcript projection with 1,800 turns. The second builds the Tracker CLI in temporary storage and checks the demo plus two Gunicorn launches against the same disposable state. The offline tests cover stale context, withdrawal, migration, private revalidation and restoring SQLite backups.

On December 31, 2026, Tracker client and OpenAPI 1.0.0 passed all three launches on macOS arm64 with Python 3.13. The client read four turns, four sections, two bill occurrences and three section turns. Invalid credentials returned 401 and revalidation returned 304.

| Two local readers, six operations per row | Median elapsed per operation |
| --- | ---: |
| Assemble all turns, 100 per page | 153 ms |
| Assemble all turns, 500 per page | 39 ms |
| Full recording in one request | 16 ms |
| One bill lookup | 8 ms |

The temporary state occupied 551,131 bytes without real media. The reported child peak RSS was 47.5 MiB, a per-process observation that cannot size the host. Every page revalidates and parses the revision. Larger pages reduce that work. Repeat on the target host with representative volumes before changing defaults. Measure total memory across workers, disk growth and CPU separately.

## Host setup

1. Keep port 8765 closed externally. Restrict administration, disable public app ingress on both IP families and keep Tracker's site deployment separate. Install a supported Python and uv. Install locked releases with `uv sync --locked --no-dev` in permanent versioned directories under `/opt/meeting-media`. Point `current` to the selected release. Keep releases read-only for service accounts.
2. Create a fixed working directory at `/srv/meeting-media` with `config` linked to `/opt/meeting-media/current/config`. Mount persistent local storage at `/srv/meeting-media/.state/production`. A persistent bind mount from a dedicated directory on the instance SSD works for the pilot. Configure the mount across reboots. Verify its source and identity with `findmnt --mountpoint /srv/meeting-media/.state/production` **before any writer runs**. The unit refuses a plain directory.
3. Create a dedicated non-login `media-api` user and `media-read` group. Use a separate writer account. SQLite needs access to adjacent WAL and shared-memory files even with a read-only connection. Give the writer ownership of the state root, set its group to `media-read` and use setgid directory permissions for sidecar creation. Ensure both processes can use the sidecars. Restrict audio, blobs, ASR, reviews and other subdirectories to the writer. The service namespace mounts the main database read-only and the app opens it with `mode=ro`. Never use SQLite immutable mode with an active writer. Verify permissions with the writer both stopped and running before accepting the host.
4. Put only `TRANSCRIPT_API_TOKEN` in root-owned mode 0600 `/etc/meeting-media/api.env`. Generate a fresh high-entropy token through the deployment secret mechanism. Give Tracker's separate account the matching token and `TRANSCRIPT_API_BASE_URL=http://127.0.0.1:8765/v1` through its private runtime. Tracker has no state group membership. Never grant the API vendor keys. Avoid shell tracing, access logs and secret-bearing arguments.
5. Stop the API and pause writers for upgrades. Back up existing state first. As the writer, run the following twice from the fixed directory and verify the schema. Never run it from a release directory.

```sh
cd /srv/meeting-media
/opt/meeting-media/current/.venv/bin/meeting-media --config config/production.toml status
```

6. Install [the unit](../deploy/meeting-media.service) under `/etc/systemd/system/`. Validate with `systemd-analyze verify /etc/systemd/system/meeting-media.service`, then run `systemctl daemon-reload` and `systemctl enable --now meeting-media`. Confirm the listener with `ss -ltn`. Check the journal for startup failures and verify the service cannot write the main database. Recheck mount enforcement on a disposable host.

## Acceptance and restart

With both environment variables supplied privately, run the production connectivity check from a trusted operator account.

```sh
/opt/meeting-media/current/.venv/bin/python -m meeting_media.smoke --date 2027-01-05
```

Choose an eligible Montana day. This checks 401, 405, private cache headers, authenticated discovery, conditional GET and the disabled analysis route. An empty day is valid. For a local demo use `--demo` instead of `--date` to check fictional meeting, bill and recording data.

Run Tracker's packaged command from its own account with `--smoke day YYYY-MM-DD --revalidate`. Once real data exists, compare the authorized recording and bill probes with the official playback, sections and revisions. Repeat after `systemctl restart meeting-media`. Keep automatic processing disabled. To rotate the bearer, pause the consumer, replace both private secrets, restart the service, verify the prior token fails and repeat acceptance before resuming.

## Backup, recovery and alerts

- Pause all writers, including manual reviews. Use SQLite online backup on each database, including the ASR jobs ledger. Copy matching non-database files into the same restricted snapshot. Exclude transient SQLite sidecars. See the [restore test](../tests/test_production.py). Check integrity and retain an encrypted off-host copy outside the public site bucket. Configure retention and verify restore before accepting irreplaceable data.
- Restore into isolation with no vendor credentials. Verify integrity, expected pinned reads, blob availability, current withdrawals, attribution decisions and ledger history. Stop the API before replacing files or switching mounts. Resolve any uncertain paid jobs before allowing submissions.
- For a code rollback, pause the consumer and writers, stop the API, switch `current` to the last schema-compatible release, restart and retest. The factory rejects schema mismatches. Never downgrade a live database in place.
- Alert on failed backups, restart loops, repeated 503s, memory pressure and low disk space. Start with a disk warning at 75% and block new acquisition when there is insufficient room for the next recording, temporary files and backup. Validate thresholds against measured use on Lightsail.
