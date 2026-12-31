# Legislative transcripts · working checklist

Last updated 2026-12-31 on `transcription-testing`. Start here after a break. Keep private inputs, annotations and generated reports out of commits.

## What we are building

Capitol Tracker's backend will query our private read-only transcript API on demand. It owns legislative data and profile routes. This service owns audio, transcript revisions, evidence, review and speaker decisions. We chose ElevenLabs Scribe v3 after listening tests. Official captions missed material and mangled names. Preserve them as separate evidence. Use official legislative timestamps as estimated navigation boundaries, flag ten-second edges and preserve repeated readings.

Keep original text, audio times, word references and turn IDs immutable. Display copies can format spoken bill numbers. Compact v1 stays anonymous for later LLM summaries. Default display stays anonymous too. Private `attribution=reviewed` display is opt-in, with a recording-wide attribution revision. Join by asset, transcript revision and turn ID. Split speaker numbers may differ. Verification and release are separate decisions. Staff and witness identities stay private. No public endpoint.

## Current checkpoint — bundled reference data

- [x] Base attribution, evaluation and worksheet commands (27bc0e0), reviewed API (4baa866), rules-2 hardening (a620987). See [operator guide](docs/speaker-attribution.md) and [Tracker contract](docs/capitol-tracker.md). The local design spec is TRANSCRIPT-ATTRIBUTION-SPEC.md.
- [x] Inspect private `reference-v1-handoff/`. Both sessions passed offline validation. Session 2 is 2025 (154 legislators, 1,759 bills). Session 3 is 2027 (150 legislators, 399 bills at export). Never substitute sessions. Track the schema and synthetic cases only. The real mirror and meeting file stay local.
- [x] Pin session 2 in the isolated benchmark ledger. Validate meeting-97.json against that manifest, committee, roster, assignments and numeric bill. House Judiciary JUH 11, meeting 97, hearing 154, HB 121 ID 2127. Distinguish the owner's clip bounds from official marker times.
- [x] Preserve the supplied contract in offline tests, including malformed pairs and unchanged previous pointers.
- [x] Use observed session names as review leads. All exported terms and memberships are observed on Dec 31, 2026. They do not prove attendance or who occupied a seat on a particular day. Fourteen historical seats have competing rows. Require corroboration and flag conflicts. Never backdate observed terms or auto-verify a chair, sponsor or witness.
- [x] Keep name spelling corrections separate from speaker identity. Cite the original text and require a distinct editorial decision.
- [x] Freeze new predictions for Judiciary and the held-out Senate floor clip using saved audio and results only. Compare coverage against rules-2. Record failures and unknowns. Generate independent and assisted review pages with context, samples, affected scope and fast decisions.
- [x] Owner reviewed 177 turns and corrected the reference, saved under .state/benchmark/attribution/judiciary-reviewed-v2. Preserve original labels and the separate chair decisions. No automatic transfer of reviews between runs.
- [x] Rules-4 scopes names to exchanges and separates organization, role, capacity and stance. Compare results below on the corrected sample. Development data informed these rules.
- [ ] Prioritize organization evidence and legislator recognition. Review the short list before relaxing any thresholds. Keep prior chair decisions scoped to their checked turns. Resolve conflicting seats with Tracker before any release. A repeated witness can change clients. Never infer lobbying status from a role.
- [ ] Validate on an ordinary shorter committee hearing with independently checked affiliations before generalizing. The Senate excerpt only checks behavior in a different setting. Do not request more transcription without approval.

### Evidence to preserve

- Saved 2025-01-10 HB 121 audio covers [125000,12123000) ms. Normalized timestamps already include the offset. 1,645 turns, 70 anonymous labels, 11 zero-width turns. Labels are not a person count. Baseline rules-2 proposed names on 431 turns. Senate floor SB 63 held-out sample has 13 turns and no baseline names.
- Baseline run IDs are `cfc15e2a92e8def37aa50e4906faf6ddd33321b2b850e39e648415ff9104df08` and `0ccc631e4648f58557f94ecf0238839d4ed26a39d7213944d28a7ffa1adb83a9`. Private files live in .state/benchmark/attribution. Previous transcription flags do not establish speaker identity.
- Keep new ASR jobs, vendor calls, voice identification, F7 LLM experiments and public release deferred. The private [hearing analysis workflow](docs/hearing-analysis.md) supports offline extraction and summaries. Preserve quote links and invalidate named derivatives on mapping changes.

### Current replay · rules-4

See [offline replay instructions](docs/speaker-attribution.md#bundled-tracker-handoff). Frozen inputs and private reports are under .state/benchmark/attribution. Open worksheets/{run}/summary.html for the local hearing comparison or assisted-0.html for decisions.

- Snapshot `bb8640e485532247447b60deb97ad050bd7eff9e1a39b3d2f45866b2c8e6cf63`.
- Judiciary `2e0a16fcaf296725b656be875527a7eb7118a12e254100eccb0313e9b5649663`. Compared with rules-3, correct names increased from 30 to 94 on 177 labeled turns. Proposed names decreased from 431 to 386 across the full hearing. The 13 organization exchanges have no independent affiliation scores.
- Senate `7bbb7d9c7c13a258377bf90e2cd10dea66d5a9cbec3362be38946bbb53744dee`. One recognition lead and no proposals. No independent labels.

## Hearing analysis

- [x] Replay a 45-turn HB 121 sample with assistant-authored replies and check audio citations. Keep speaker review separate. Only verified legislator mappings can supply official names and IDs.
- [ ] Run an automatic model on the same sample. Check representation versus employment, personal testimony, conditional positions and amendments against the audio. Speaker labels alone cannot score these fields.
- [ ] If the sample holds up, compare the full section with an ordinary short hearing before enabling routine use. Keep drafts private and require editorial approval for Tracker reads.

## After Capitol Tracker deploys

- [ ] Owner supplied the future site base `http://projects.montanafreepress.org/capitol-tracker-2027`. It is not live. Use bundled files only. Do not probe, configure credentials or enable a schedule now.
- [ ] Confirm the actual private export path, HTTPS and authorization with Tracker. The site URL alone does not establish a private endpoint. The importer appends `reference/v1/sessions/3/latest.json` to reference_base. Confirm a direct HTTPS URL before sending a dedicated TRACKER_REFERENCE_TOKEN. Never forward TRANSCRIPT_API_TOKEN. A private file mirror also works.
- [ ] In development, verify hashes, session scope, coverage, ETags, unchanged objects and last-good fallback. Confirm 2027 staffing gaps with Tracker. Run status before serving to migrate. Compare the local demo with the deployed consumer, including pagination, rollback, withdrawal and private cache isolation.
- [ ] After sign-off, switch the configured source and explicitly enable refresh. Intended cadence is 20 minutes with coalesced missing-bill requests, daily upstream roster checks, stale roster after 24 hours and stale bills after two cycles. Keep historical runs pinned. No network activity during transcript reads.
- [ ] Separately agree on ASR budget, archive coverage, human editorial policy, downstream summaries and public release before expanding operations.

## Verification before commits

Run `uv run --locked pytest -q`, `uv run --locked ruff check src tests`, `uv run --locked ruff format --check src tests`, `uv run --locked mypy src --check-untyped-defs` and `git diff --check`. Regenerate docs/openapi.json with `uv run --locked python -m meeting_media.openapi` if the API changes. Check staged files explicitly.
