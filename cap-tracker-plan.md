# Capitol Tracker handoff • Private transcript ingestion

**Deliverable for the Tracker team** — A server-side client and a manually runnable command that can load a meeting, recording or bill's proceedings into structured private data. Return typed objects in memory by default. Provide a smoke-test mode that reports counts and timings without printing transcripts. No UI, public routes, summaries or permanent transcript database are required.

Tracker owns legislative identifiers, profile resolution and its public site. The legislative-transcript-service repository owns recordings, text, timestamps, sections, revisions, speaker decisions and withdrawal. Its v1 **display** format is structured JSON. It contains the information needed for future presentation without committing to a layout.

## 1. Build and test locally

### Runtime contract

- Implement a small client in Tracker's existing Python pipeline tooling or an equivalent standalone server-side module. Keep it callable independently of Astro, site generation and deployment. A missing token or offline service must leave the public build unaffected.
- Read `TRANSCRIPT_API_BASE_URL` ending in `/v1` and `TRANSCRIPT_API_TOKEN` from the private runtime. Use GET with `Authorization: Bearer <token>`. Encode path segments and query parameters. Allow HTTP only on loopback. Verify TLS for remote hosts and reject redirects. Never attach credentials to source video URLs.
- Keep tokens, payloads, caches and generated private data out of git, logs, CI artifacts, static HTML, public JSON, browser bundles, CloudFront and shared caches. Spoken text can contain personal names even when speaker labels are anonymous. Treat all text as untrusted plain text.
- The upstream contract lives in `docs/openapi.json` and `docs/capitol-tracker.md` in the transcript repository. Pin the tested contract version in integration tests. Validate required fields and types, accept additive fields and fail safely on unsupported versions.

### Requests and return values

The following paths are relative to the configured base. Each row can be implemented as a client method.

| GET path | Return and preserve |
| --- | --- |
| `/meetings?date=YYYY-MM-DD` | `meetings[]` for one America/Denver day. An empty array is valid. |
| `/meetings/{meeting_key}` | Same envelope for one meeting. Use the opaque key from discovery. |
| `/recordings/{asset_uuid}/sections?revision=R` | Recording navigation, `context_revision` and ordered `sections[]`, including non-bill markers. |
| `/bills/{session_id}/{bill_id}` | `occurrences[]` for the official numeric bill ID. Preserve every reading, including repeated entries on one recording. |
| `/recordings/{asset_uuid}/transcript?format=display&revision=R&limit=100` | One page of recording metadata, speakers, ordered turns and cursor. Append both `section=S` and `context_revision=C` to scope a request to one occurrence. |

**Meeting flow.** Discover by date, retain each meeting and all recording links, including empty lists. Only fetch transcript data for `ready` recordings with a revision. Preserve `archive_pending`, `not_started`, `prepared`, `processing` and `needs_review` as availability states. Calls cannot start transcription. Use `asset_uuid` for the API. The player item UUID can differ.

**Bill flow.** Start with Tracker's session and numeric bill ID. For 2027 the session ID is 3. Use the occurrence's `asset_uuid`, `revision`, `id` as `section`, and `context_revision` verbatim. Never match on a spoken number, display label or sponsor. If bounds are null, return a link to the recording internally and mark the section unresolved. A whole transcript must never be labeled as that bill's section.

**Pagination.** Start with 100 turns per request, configurable from 1 to 500. Keep the revision and all filters fixed. Pass `after=next_after` until `next_after` is null. It is an exclusive turn ID, not a page number. Check the returned asset, revision, section and context on each page. Reject duplicate or out-of-order turn IDs, nonadvancing cursors and conflicting speaker definitions. Never combine partial results from different revisions. Expose an iterator for long recordings and mark an assembled result complete only after the last page.

### Data to keep for later display

Use the wire fields below as the minimum internal model. Keep source order and nulls. A normalized structure or nested objects both work.

| Entity | Keys and fields |
| --- | --- |
| Meeting | `meeting_key`, `meeting_id`, nullable `session_id` and `legislature_id`, `day`, `committee_code`, `title`, recording links. Never fill a null interim session from the year. |
| Recording | `asset_uuid`, nullable `item_uuid`, `state`, nullable `revision`, supplied `source_video_url`. Retain associations with meetings. |
| Transcript | Key by asset and revision. Keep `meeting_key`, `duration_ms`, `provider`, `model`, `source_kind`, `timeline_status`, `audio_coverage`, `speech_coverage`, `public`, `editorial_status` and source URL. |
| Section or bill occurrence | Scope `id` by asset, revision and `context_revision`. Keep `meeting_key`, `kind`, `label`, `bills[]` with session and bill IDs, nullable `start_ms` and `end_ms`, and `alignment`. Keep all bill links for joint proceedings. |
| Turn | Stable key is `(asset_uuid, revision, id)`. Keep original `text`, nullable `display_text`, `start_ms`, `end_ms` and nullable `speaker` in the requested speaker mapping. Preserve both text fields. |
| Section membership | Keep ordered turn references and the API's `boundary` flag per section and context. A recording-wide read can return false for a turn flagged true in a section. |
| Speaker | Keep `speakers[]` indexed by local `id`, including `name` and `attribution_status`. Scope the dictionary to the recording, revision and attribution mode. A null speaker is unknown. |

Timestamps are milliseconds from the full archive start, including pre-roll. Intervals include the start and exclude the end. Never add a clip offset. A turn belongs to a section by start time and may extend past its end. Boundaries within ten seconds of an edge or crossing the end need audio review. Preserve estimated timing and unverified speech coverage. The response is private and machine-generated with `public=false` and `editorial_status=unreviewed`.

Use anonymous display for this milestone. Compact v1 omits timestamps and display metadata. If reviewed identities are added later, pin `attribution_revision` across pages, scope speaker mappings accordingly and join by asset, transcript revision and turn ID. Speaker numbers can change after review. Resolve only verified legislator IDs in the correct session. No name-based joins.

### Freshness and failures

Start with on-demand reads and no durable cache. Recheck current navigation for each new read. A previously pinned revision may still be valid after a correction. If caching is introduced, isolate by authorization context and complete URL including all filters. Revalidate with `If-None-Match`. A bodyless 304 reuses only the exact matching cached response. Never serve a withdrawn result or use stale data after an authorization failure.

| Result | Consumer action |
| --- | --- |
| 200 with empty list | Return a successful empty result. |
| 400 or 405 | Report an integration error. Check parameters, pins and method. |
| 401 | Stop, clear inaccessible results and report a credential issue without logging the bearer. |
| 404 | Treat the requested resource as unavailable. Invalidate affected data and refresh discovery as appropriate. |
| 409 `context_changed` | Discard partial sections, refresh navigation and retry once with new pins. |
| 409 `unresolved_bounds` | Retain a recording-level reference only. |
| 409 `transcript_not_ready` | Refresh the meeting later. Preserve the availability state. |
| 409 `attribution_changed` | If reviewed mode is enabled, discard named pages and restart from the current mapping. |
| Timeout or 503 | Use a bounded retry policy with backoff. Return temporary unavailability separately from an empty result. |

Never substitute captions. Log only operational metadata such as status, error code, timing and counts. Limit concurrency and avoid one request per turn.

### Local acceptance fixture

In the transcript repository, run the following in a local shell. Launch the Tracker test client with the same environment. The demo uses fictional data and a temporary database.

```sh
export TRANSCRIPT_API_TOKEN="$(openssl rand -hex 32)"
export TRANSCRIPT_API_BASE_URL=http://127.0.0.1:8765/v1
uv run --locked meeting-media serve --demo &
demo_pid=$!
# Run the Tracker integration tests once the server is listening.
# When finished, stop the demo and clear its credentials.
# kill "$demo_pid"
# unset TRANSCRIPT_API_TOKEN TRANSCRIPT_API_BASE_URL
```

If the repositories are checked out separately, the transcript team can supply synthetic response fixtures for unit tests. Keep live credentials out of test fixtures.

- [ ] Discover `2027-01-05`, meeting `mtleg:standing:session-3:101` and asset `00000000-1111-4444-8888-000000000001`.
- [ ] Fetch the recording with `limit=2`. Verify the same four ordered turns as an unpaginated read, including a null speaker and distinct original and display text.
- [ ] Fetch `/bills/3/12345` for fictional SB 208. Keep two distinct occurrences. Verify `/bills/3/208` returns no occurrences. Fetch each pinned section and preserve boundaries.
- [ ] Test 401 and ETag revalidation. Use simulated responses for unavailable recordings, withdrawals, changed context, null bounds, duplicate cursors, partial failures and retries.
- [ ] Build the public site with the client disabled and inspect output for token and fixture leakage.

## 2. Deploy independently of the site

Package the command and its dependencies as a separate release. The proposed first runtime is a dedicated Tracker user on the transcript service's Lightsail instance. This lets the deployed command use the same loopback base as the demo with a fresh production token. Loopback works only within the same host network namespace. Confirm placement with the transcript team before deployment. If the runtime is separate, obtain a private HTTPS base from them. The public Tracker URL is unrelated.

Deploy the site normally. Keep the ingestion command manual and outside the publication pipeline. Give the command no direct access to the transcript database, audio, review files or vendor credentials. Do not enable polling or public delivery.

## 3. Run live acceptance together

- [ ] From the deployed command, verify invalid credentials fail and an authenticated date lookup succeeds. Record status, count and latency. Verify a conditional request returns 304.
- [ ] Once the service team supplies an eligible ready recording, verify real meeting and bill IDs, sections, full and paged turn counts, timestamps, source links and revision consistency. An empty production list leaves this step pending.
- [ ] Repeat after a service restart. Verify the site still builds and serves independently during an outage. Test invalidation against isolated test state.
- [ ] Return the tested client and contract versions, checks passed, timings and unresolved issues to the transcript team. Exclude transcripts and credentials. Disable the command and clear private caches if rollback is needed.

## 2027 archive planning

At session closeout, plan to serve the archived Tracker entirely from its existing S3 and CloudFront deployment. Keep stable IDs and revision references now so a later export can select approved material. Decide the static format and contents then. Never copy private API responses into the public bucket. Check that the archive works with the transcript service offline. No archive implementation is needed for this handoff.

## Separate reference export

Tracker already produces private legislative reference files. See `docs/reference-v1.md` in Tracker. No live export is required for anonymous reads. For later attribution, coordinate a durable private mirror of `reference/v1/sessions/3/` with the service team. Transfer digest objects before `latest.json`. Keep audits and private HTTP caches local. The existing `CAPITOL_STAGING_REFERENCE_DIR` hook is staging-only. Agree on production delivery separately. Never reuse the transcript bearer for this direction.
