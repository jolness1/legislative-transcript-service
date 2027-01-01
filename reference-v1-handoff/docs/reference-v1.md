# Private legislative reference export

The tracker produces version 1 files. The transcription service owns evidence, identification decisions, refresh queues, stale scoring and all transcript access. No transcript, token, browser integration, deployment or scheduler is required here.

## Build and verify

Run from the repository root with the project Python dependencies, including jsonschema 4. These two commands read the state API and write an ignored local mirror. They do not invoke the public site pipeline.

```sh
.venv/bin/python -m scripts.pipeline.reference --config config/session.json --output .artifacts/reference-pins --refresh
.venv/bin/python -m scripts.pipeline.reference --config config/session-2027.json --output .artifacts/reference-pins --refresh --routes "$(node -p "require('./scripts/local-preview.cjs').findPreview().workspace")"
```

Omit `--routes` if there is no prepared preview. Unverified profiles stay null. For both configs, replace `--refresh` with `--cached-only` to replay the last acquisition from `.pipeline-cache/reference-http`. Offline is the default. Supply `--cache DIR` for a different private cache. Use a separate output for tests. A reproducible replay of the December 31 observations used these arguments.

```sh
preview=$(node -p "require('./scripts/local-preview.cjs').findPreview().workspace")
.venv/bin/python -m scripts.pipeline.reference --config config/session.json --output .artifacts/reference-handoff --cached-only --as-of 2026-12-31T17:19:00Z
.venv/bin/python -m scripts.pipeline.reference --config config/session-2027.json --output .artifacts/reference-handoff --cached-only --as-of 2026-12-31T17:19:00Z --routes "$preview"
```

The UTC test clock sets checked_at. It cannot place an observation before it was acquired. The roster timestamp is the oldest contributing observation. A cache replay preserves source times. Successful standalone live checks record validation times even for unchanged bytes. The prepared site supplies conservative HTTP cache timestamps, which can predate revalidation of identical responses. Use `--status` in place of the acquisition flag to verify the latest pair and inspect age, last success, coverage and error. Staleness thresholds are 24 hours and 40 minutes for active processing. Historical consumers pin a manifest.

To supply raw fixtures use `--fixtures DIR` instead of an acquisition flag. Files are named legislators.json, standing.json, bills.json and observations.json. Optional files are nonstanding.json, staff.json and hearings.json. Use the raw arrays or complete content wrappers. Observations map each source name to a timestamp with timezone. Fixture mode omits the Montana volume floors. It never fills missing fields from a live service. The separate [shared fixture](../tests/fixtures/reference-v1) contains the exact canonical **output** objects and a resolved latest.json. Apply each invalid.json path/value change independently and recompute the affected content hash except for manifest edits. Validate with [the schema](../config/reference-v1.schema.json) and the cross-object checks in packages/data/reference_store.py. The hashes cover sorted, compact UTF-8 bytes without a newline.

## Staging and recovery

Set `CAPITOL_STAGING_REFERENCE_DIR` to an absolute, durable, private POSIX directory accessible to a single staging writer. Leave it unset to disable the hook. The integration runs after validated normalization and the successful Astro build so it can confirm emitted routes. It compares the cached bulk response with the site's exact inventory and individual records, plus the saved session inputs. Only supplemental requests use the separate private-http cache. Offline builds never fetch. Staging logs an optional failure in the run report without failing the site. The production pipeline ignores this setting.

```sh
CAPITOL_STAGING_REFERENCE_DIR="$PWD/.artifacts/reference-stage" npm run local:build
.venv/bin/python -m scripts.pipeline.reference --config config/session-2027.json --output .artifacts/reference-stage --status
# Only when deliberately restoring the prior pair
.venv/bin/python -m scripts.pipeline.reference --config config/session-2027.json --output .artifacts/reference-stage --restore
```

Mirror only `reference/v1/sessions/{session_id}/` by private file transfer. Keep audit and private-http local. The writer locks each session, checks chronology and loss, writes digest objects, reads and verifies both, saves the prior manifest, then atomically replaces latest.json. Explicit restore validates the previous pair and retains the newer timestamp as a lower limit for future writes. Keep the full private directory across runners. No site rollback, cleanup or reference operation deletes pinned objects. The write and lock assumptions require local filesystem semantics. An ephemeral CI runner alone provides no durable mirror.

Read latest.json once per check, then fetch only changed `roster/{sha256}.json` and `bills/{sha256}.json`. Pin the manifest and both hashes. A private HTTP mirror should send `Cache-Control: private, max-age=60, must-revalidate` and an ETag for latest, and `private, max-age=31536000, immutable` for digest objects. The file transport rereads the pointer directly. During session the intended consumer cadence is 20 minutes, with daily roster revalidation upstream and a coalesced refresh on a missing bill. No schedules were changed.

Each private `audit/{session_id}/{manifest_hash}/report.json` includes counts, source hashes and observation times, original dates, unresolved IDs, leadership conflicts, staff roles, and row additions, losses and before/after changes. The first diff compares with an empty baseline. Suspect core losses above 10% with more than one missing ID fail promotion. Standalone nonfixture checks also require 140 legislators, 30 committees, 400 assignments and 1,700 bills for the closed 2025 session. Review those Montana-specific safeguards before using this for a different legislature.

## Dates and corrections

Observed rows give context only. No inferred service dates or attendance. Preserve every snapshot. Distinct membership IDs remain separate even for the same legislator and committee. Competing seats remain unresolved. The site retains its stricter current-assignment checks. Existing session overrides are validated and only relevant approved names, positions and committee display names feed this projection. Route keys require the same effective name, source ID, active release record and generated page. Site year 2027 cannot link session 2.

For confirmed corrections supply `--review FILE` or use `inputs/session-overrides/reference-{session_id}.json`. Include session_id and a records array. Each record needs source, reason, date, entity, start and end. Dates are Montana YYYY-MM-DD, inclusive start and exclusive end, with null for one open bound. A term needs legislator id, chamber H or S and district. Supply all confirmed terms for that person together. A vacancy takes chamber and district and stays in the private evidence report without inventing an occupant. For memberships or staff_memberships provide kind and assignment id. Only use these bounds with documented evidence. The exporter never elevates the state's ambiguous date fields automatically.

## Source audit and change report, December 31, 2026

Compared the checked-in legislators, committees and bills OpenAPI documents with fresh responses from https://api.legmt.gov. The first number below is for session 2, ordinal 20251, legislature 2/69. The second is session 3, ordinal 20271, legislature 3/70. Legislature IDs came from session metadata. Requests used seven and five HTTP calls respectively including two and one staff pages. No membership fallback was needed.

| Request and join | Observed counts and discrepancies |
| --- | --- |
| POST /legislators/v1/legislators/search?limit=2000 with sessionIds. Join id through sessionMemberships[].session.id and its legislature. | 154 / 150 rows. All supplied firstName, lastName, chamber, district.number and both dates. displayName, namePrefix and nameSuffix were null for all. middleName null for 153 / 149. position null for 124 / 120. Its enum names leadership offices, with no session-specific bounds. |
| GET /committees/v1/standingCommittees/findBySessionId?sessionId and /committees/v1/nonStandingCommittees/findByLegislatureId?legislatureId | 67 / 42 standing and 30 / 0 nonstanding. Use kind and id, with committeeDetails.committeeCode.code and name for lookup. All arrays present despite missing memberships in the StandingCommittee schema. Standing 52 JFDH had a known empty array in 2025. Excluded CWH and CWS in both sessions. |
| memberships[].id, legislatorId, type.code and dates | 1,192 / 705 raw. No unresolved legislators, missing bounds or unknown roles. CH, VC and ME identify chair, vice-chair and member. After filtering the whole chambers, 1,042 / 555 assignments across 95 / 40 committees. Missing standing arrays trigger scoped legislator reads with deduplication. Nonstanding arrays use the committee lookup. |
| staffMemberships[].staffId to StaffMember.id via POST /legislators/v1/staffMembers/search with staffMemberIds, limit 50 and page-number offset | 255 / 12 assignments with both dates and staffMembershipType.code. All 83 / 10 requested people resolved. No null titles. displayName null 81 / 10, startDate null 19 / 0, endDate null 81 / 10. Exported 82 / 9 staff and 253 / 11 assignments after exclusions. CL clerk counts 28 / 3 and AT attorney counts 25 / 3. Empty staff arrays for 2 / 30 exported committees, including 2027 House Judiciary. Complete enumeration does not establish complete staffing. |
| POST /bills/v1/bills/search, sessionIds, limit 9999, offset 0. Match sessionId and id before extracting billType.code and billNumber. | 4,495 / 4,686 records. Excluded 2,736 / 4,287 untyped, unnumbered drafts. All 1,759 / 399 numbered sponsors resolved by legislator ID. carrierId null 1,105 / 399. Every non-null carrier resolved. No conflicting joins. drafterStaffMemberId present throughout, with no inference of attendance. No bulk cosponsors supplied. |
| GET /committees/v1/standingCommitteeMeetingBillHearings/findBySessionId?sessionId=2 | 3,555 hearings. All committeeMeeting.standingCommittee IDs and codes matched, all billId values resolved. Hearing 154 links January 10 at 08:00, meeting 97, House Judiciary 11 JUH, to HB 121 ID 2127. Sponsor 103 Kerri Seekins-Crowe, carrier 44 John Fuller. Drafter 107 resolves in the staff namespace. |

The private meeting-97.json includes all 154 session legislators, 20 observed assignments and three staff assignments, including attorney 30 and clerk 282. No 2025 profile links were emitted. All 150 current profile keys matched the prepared 2027 routes. The prepared site's 358 bills were kept separate from the 399-bill live sample. External memberships supply no lobbying evidence.

### Editorial exceptions

Both session searches returned these rows. Singular conflicts are suppressed. Historical leadership is unavailable because the source reuses current positions. The dates below are raw values.

| Office | Source ID and person | Start | End |
| --- | --- | --- | --- |
| House speaker | 57 Katie Zolnikov | 2027-01-04 | 2028-12-31 |
| House speaker | 102 Brandon Ler | 2024-11-05 | 2028-12-31 |
| House majority leader | 16 Steve Fitzpatrick | 2024-11-05 | 2028-12-31 |
| House majority leader | 241 Tom Millett | 2024-11-05 | 2028-12-31 |
| Senate majority leader | 8 Tom McGillvray | 2024-11-05 | 2028-12-31 |
| Senate majority leader | 37 Sue Vinton | 2025-01-06 | 2028-12-31 |

Fourteen 2025 seats have competing source rows. For example HD 87 lists Ron Marshall 139 through 2025-03-03 and Terry Nelson 307 from 2025-01-06. Emma Kerr-Carpenter 34 appears only in SD 23 and Denise Joy 304 has a 2027-01-04 start in the 2025 search. The local replacement notes do not resolve exact dates. No verified vacancy bounds were available. See competing_seats and source_dates in the private report for all IDs. The schemas describe start and end as dates without defining service semantics or inclusivity.

### Verification

```sh
.venv/bin/python -m unittest discover -s tests/pipeline -p test_reference.py
.venv/bin/python -m unittest discover -s tests/pipeline
CAPITOL_STAGING_REFERENCE_DIR="$PWD/.artifacts/reference-stage" npm run local:build
```

The full suite uses loopback HTTP in two document tests. The reference tests use files and disable network access during offline replay. The prepared release 41bf9e3995284aa0 retained all 1,991 public build files byte for byte. No pytest dependency is needed.
