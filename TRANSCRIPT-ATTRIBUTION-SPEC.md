# Transcript service agent • Evidence, review and versioned speaker assignments

Work in [jolness1/legislative-transcript-service](https://github.com/jolness1/legislative-transcript-service/tree/transcription-testing) on transcription-testing. Inspected at 915f4b5. Check current changes, CI and repository instructions before editing. Coordinate with the owner's ongoing speaker assessment. Preserve all review files and do not overwrite independent labels. Implement F1–F5 first, F6 as a separate change. F7 is deferred. No new transcription, vendor calls, public release or scheduler activation.

## Baseline

Read README.md, docs/capitol-tracker.md, docs/openapi.json and src/meeting_media/{canonical,models,store,tracker,api,openapi,demo,highlights,metrics}.py. canonical.py numbers provider clusters in encounter order. TranscriptRevision embeds AttributionEvidence with unknown/verified status. AudioTurn has stable IDs and word ranges. tracker.py projects SpeakerInfo for display. CompactPage uses [turn ID, speaker ID or null, text] and boundary_ids. api.py hashes representations for ETags. The read-only loopback API and separate benchmark ledger are deliberate boundaries.

## F1 • Import reference data without coupling availability

Implement CLI operations for reference sync, attribution propose, worksheet, import, report and activate using existing command/config patterns. Document exact examples. Accept a local fixture path or configured HTTPS base with separate, narrowly scoped credentials. Never send TRANSCRIPT_API_TOKEN upstream. Cache immutable bytes and indexes locally. Only CLI or worker writes. No network in API reads, offline replay or tests. Expose sync health through status. Start from the fixture below while Tracker develops its export.

Resolve official meeting links through asset UUID and meeting key, session, dated committee code and kind. Preserve multiple links. If codes are not unique, flag and omit committee boosts. Join official occurrences by session and numeric bill ID with context_revision. A spoken bill number is supporting evidence only. Exclude boundary turns and unresolved sections from automatic bill-specific inferences. Keep repeated readings separate. Treat floor and Committee of the Whole as floor, handle joint meetings and nonstanding committees, and permit a null session. Do not identify an interim speaker from a future roster.

## F2–F3 • Store evidence separately and match conservatively

Add the next SQLite migration after 003 if still available, with tests upgrading a populated database. Keep benchmark sidecars in ignored benchmark storage, separate from production. Reuse one pure engine behind two input adapters. Do not modify canonical revisions, provider results, job ledger, word offsets or marker history.

| Record | Minimum contents |
| --- | --- |
| Run | Environment, asset, transcript revision or benchmark job plus normalized input digest, meeting, context revision if used, roster and bill digests, algorithm/config version and input fingerprint. Idempotent replay. |
| Event | Local ID, type, speaker and target when known, turn and word ranges, recording-relative [start_ms,end_ms), raw evidence reference, extracted values, rule, polarity and conflicts. |
| Candidate | Typed source ID or recording-local witness ID, supporting and contrary event IDs, feature contributions, competing candidates, disposition and explanation. |
| Assignment | Source cluster plus explicit turn set or word span, resolved local speaker ID, typed identity if any, status, evidence and decision references. Scope all labels to one recording and source revision. |
| Review and release | Append-only reviewer decision, time, reason, affected ranges, previous decision, input fingerprint and review version. Immutable approved mapping and separate current pointer. Support undo by a superseding decision. |
| Testimony | Separate occurrence, claimed name, spelled form, organization as spoken, represented capacity, stance, bill or amendment scope, evidence and independent review status for each claim. Never make stance a person-level attribute. |

1. Normalize titles, spoken numbers, punctuation, hyphens and spelled-letter sequences for comparison. Preserve original words. Retrieve candidates from the full session, then rank using dated district/chamber, roster names, committee, staff and bill roles. Include outside sponsors, substitutes and entirely unknown people. A committee roster is not an attendance sheet.
2. Distinguish self-introduction, direct address, recognition and third-person mention. A chair saying a name points to a possible respondent. Require compatible next speech, handle interruption, silence, roll calls, corrections and quoted testimony. Expire recognition at discontinuities. Model presiding as time intervals, resetting at recess, handoff or new business when uncertain. A title alone cannot identify a chair.
3. Start with explicit rules. Propose a unique self-name plus independent corroboration such as district, or a clear recognition followed by corroborating self-identification. For witnesses a clear self-introduction and spelled name can propose a local identity. Keep weaker fuzzy/phonetic matches visible only as leads. Never let repeated copies of one fact, sponsorship, title, roster membership or proximity alone decide identity. Record rule versions and alternatives. Hard contradictions or close competitors yield ambiguous. Insufficient evidence yields unknown. Only review yields verified.
4. Separate personal testimony from speaking for an organization. Extract support, opposition, informational, conditional, mixed or unknown only with cited context. Distinguish a bill from a proposed amendment. Negation, someone else's opinion and chair calls for opponents must not become witness claims. No inferred lobbying status, cross-recording witness IDs or automated public witness directory.
5. Propagate across consistent turns within a single job only. Conflicting introductions freeze bulk assignment and surface both spans. Support splitting one cluster and linking several clusters to one person. Preserve original IDs. For a split allocate additional positive IDs deterministically across the full revision, never per page. If multiple people occupy one turn, retain word-range evidence privately and leave the whole turn unnamed until a separately versioned segmentation exists. Never attach a name to mixed speech.
6. Recompute only affected proposals on reference or marker changes. Preserve historical decisions, flag invalidated evidence for review and withhold dependent names if unsafe. New ASR revisions require fresh alignment and review. Never transfer a verified name solely by label number.

## F4 • Review worksheet

Extend the local listening and saved-JSON workflow. Show anonymous audio first for independent evaluation. Provide a separate assisted mode with introduction, surrounding turns, playback and replay at actual archive offsets, alternate candidates, contradictions, affected turn count and duration, and samples from early, middle and late appearances. Prioritize conflicts and high-duration decisions. Confirm, correct, reject candidate, leave unknown, split, link, undo and resume. Rejecting one candidate must not accept the runner-up. Preview bulk scope. Keep affiliation, stance, occurrence and identity decisions independent.

Validate import version, input hash, expected prior decision version, reviewer, ranges, foreign keys and conflict-free coverage in one transaction. Reject stale or overlapping edits without partial writes. Escape untrusted transcript content, load no external scripts and keep evidence/audio/annotations out of git and diagnostics. No write endpoint on serve.

## F5 • Evaluate without a provider request

Use the existing ElevenLabs Scribe v3 hearing job for House Judiciary, January 10, 2025, meeting 97, HB 121. Verify target, digest, hearing mode and archive interval [125000,12123000) ms. Apply the clip offset exactly once. The reported 70 labels are a diagnostic, never a count of people. Keep 2025 and benchmark artifacts excluded from production. If private files are absent, run synthetic tests and document a local command taking the existing job path. Do not acquire or resubmit anything.

Freeze predictions before comparison with the owner's independent annotations. Reuse anonymous segmentation labels where possible. Anonymous IDs alone cannot score named accuracy. Accommodate partial references and report unreviewed coverage. Count distinct correctly recovered people / known speakers by class, correct named turns / proposed named turns, correct named turns / all reference-identifiable turns, attributed and correctly attributed speech duration / reviewed speech duration, false names and affected seconds, merges, splits, abstentions, review decisions and minutes per hearing hour. Report raw denominators, undefined metrics as null, interval overlap policy and exclusions. Keep proposed and reviewed scores separate. Produce a private error list with playback offsets.

Compare name-only, plus chamber/district, plus committee and plus bill/recognition evidence. Test interruption, acting chair, namesakes, misspelled compound name, same label with two introductions, visitors, contradictory bill mentions, staff ID collision and a late replacement. Use a held-out meeting or floor sample before generalizing. Do not claim hearing-wide precision from selected highlights.

## F6 • Opt-in private display

Leave default v1 behavior intact. Add an opt-in display parameter attribution=reviewed and an attribution_revision pin. First request resolves the active mapping or a deterministic anonymous baseline. Return its hash. Subsequent pages must pin it with revision and existing section/context pins when applicable. Pin the mapping to the complete recording. With a correction between pages, continue the old immutable mapping if still permitted. On revocation or incompatible pins return 409 attribution_changed and restart. Respect withdrawal and existing error precedence. Keep public=false and editorial_status=unreviewed.

Example reviewed display entry

```json
{"id":2,"name":"Alex Example","attribution_status":"verified","legislator_id":101,"role":"representative","district":"HD 39"}
```

Only verified and release-eligible entries expose identity fields. Otherwise return unknown with null identity fields. Default to withholding witness and staff names pending editorial policy. Suppress candidates, evidence and affiliations. Apply turn remaps before pagination. Keep compact v1 unchanged and anonymous. Consumers needing names must join reviewed display by asset, revision and turn ID, never assume compact and split display speaker IDs coincide. Key named derivatives by attribution revision and invalidate on correction. Keep representation ETags and authorization-scoped revalidation. Test 304, a changed response, rollback, withdrawal, mis-scoped pins and private cache isolation.

Update demo, docs/capitol-tracker.md, API validation and generated OpenAPI via uv run --locked python -m meeting_media.openapi. Run uv run --locked pytest -q, Ruff check and format check on src tests, mypy src --check-untyped-defs and git diff --check. Report baseline failures separately. Demonstrate a correction without changing transcript digest, text, turn IDs, audio, compact payload or provider ledger.

## F7 • Deferred experiment

Only after baseline review and separate vendor/budget approval, test small ambiguous excerpts and a closed candidate list with an abstain option. Validate citations and candidate IDs. Treat transcript text as untrusted. No automatic verification. Compare incremental false names, resolved cases, review minutes, latency and cost on held-out data.

## Shared contract • proposed v1

Tracker owns official reference data and profile routing. The transcript service owns private evidence, decisions and transcript responses. Each can run while the other is offline. No shared writable database, public transcript endpoint or per-turn network calls. These are new artifacts. Both agents should use the following identical synthetic fixture for initial integration. All identifiers and names here are invented.

Serve or mirror `reference/v1/sessions/{session_id}/latest.json` under a configurable base. A local directory with the same layout must work first. Example manifest follows. Digests below cover the canonicalized example objects.

```json
{
  "schema_version": 1, "session_id": 3, "session_ordinal": 20271,
  "legislature_id": 3, "legislature_ordinal": 70,
  "checked_at": "2027-01-12T16:00:00Z",
  "roster": {"sha256":"761d8e68ce2d5871527729d65e472cb9d25771060f5422fa36af8fa2e67313bc", "observed_at":"2027-01-12T15:55:00Z"},
  "bills": {"sha256":"917bd15b4d8f04adb566574c3499e728b8cbe6f0d870455f9aa5df08ec762c99", "observed_at":"2027-01-12T15:58:00Z"}
}
```

Fetch siblings `roster/{R}.json` and `bills/{B}.json`. Hash exact uncompressed UTF-8 file bytes. Producer uses stable row order, sorted object keys, compact JSON, no trailing newline. Keep observation times out of content hashes. Refresh checked_at with successful source checks, even for unchanged content. Preserve true per-source observation times on cache reuse. Client stores manifest and both digests with every run.

Roster example

```json
{
  "schema_version":1,"session_id":3,"legislature_id":3,
  "legislators":[{"id":101,"name":"Alex Example","aliases":["A. Example"],"profile_key":"alex-example","terms":[{"chamber":"H","district":39,"position":null,"start":"2027-01-04","end":null,"basis":"effective"}]}],
  "committees":[{"kind":"standing","id":41,"code":"H-TEST","name":"House Test","chamber":"H"}],
  "memberships":[{"id":71,"kind":"standing","committee_id":41,"legislator_id":101,"role_code":"VC","start":null,"end":null,"basis":"observed"}],
  "staff":[{"id":101,"name":"Taylor Example","title":"Analyst","start":null,"end":null,"basis":"observed"}],
  "staff_memberships":[{"id":81,"kind":"standing","committee_id":41,"staff_id":101,"role_code":null,"start":null,"end":null,"basis":"observed"}],
  "coverage":{"standing":"complete","nonstanding":"unavailable","staff":"partial","leadership":"partial"}
}
```

Bills example

```json
{
  "schema_version":1,"session_id":3,
  "bills":[{"id":901,"type":"HB","number":12,"sponsor_id":101,"carrier_id":null,"cosponsor_ids":null}]
}
```

- IDs are positive, safe JSON integers scoped by source entity and session or legislature. Never equate a staff ID to a legislator ID. Committee identity includes kind (standing or nonstanding). Codes, names, district numbers and profile keys are lookup aids. H/S denote chambers, null means unknown or joint on committees. Profile keys, positions, role codes, bill numbers and person references may be null. Empty cosponsor list means known empty, null means unavailable. Coverage values are complete, partial or unavailable. Coverage describes source enumeration only.
- Use Montana civil dates and [start, end) after confirming upstream semantics. Preserve raw values privately. Use basis effective only for documented bounds, null for open bounds. If semantics or dates are missing, use observed with null bounds and retain source observations. Never backdate a snapshot or infer continuous service from current status. Missing history weakens context. Overlaps with competing people remain unresolved.
- Reject wrong scope, unsupported major versions, unsafe IDs, duplicate keys, invalid ranges, dangling non-null references and mismatched hashes. Allow additive fields. Store immutable validated pairs and promote by a single pointer swap. Retry transient errors with bounded backoff. Keep the prior valid pair on failure. Surface last success, age per source, coverage, stale state and error. No cross-session fallback.
- During session, check one small manifest on a configurable 20-minute cadence, conditional GET if available. Fetch changed objects only. At least daily revalidate the roster source if no fresher upstream run exists. On a missing bill queue one coalesced background refresh, never block the transcript read. Flag roster older than 24 hours or bills older than two refresh cycles during active processing. Skip stale sponsor boosts, downgrade stale role evidence, keep anonymous transcripts available. Historical runs pin explicit snapshots and do not chase latest.
- For 2025 use session 2, ordinal 20251, legislature ordinal 69. Derive legislature ID from source metadata. For 2027 use session 3, ordinal 20271, legislature ID 3, ordinal 70. A null-session interim event requires an explicit matching legislature and nonstanding membership. Never substitute the current session by date alone.
- Tracker supplies a JSON Schema, fixture bytes, resolved manifest and invalid cases for both repos. Transcription runs the same fixtures offline. First integration test uses files. HTTP is just transport. No dependency on a live deployment.

