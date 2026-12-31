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
- [ ] **Stop for owner review.** Preserve any independent labels. Listen blind first, then inspect assisted proposals. Check early/middle/late appearances, conflicts, split clusters and namesakes. Save separate JSON downloads. No need to listen to the whole hearing. Only label turns actually checked.
- [ ] Once independent labels arrive, compare the same turns across frozen runs. Check input identity before copying labels into a new file. Report named precision/recall, people recovered, duration, false names, merges/splits, abstentions and review cost. Report sample exclusions and unreviewed coverage. Do not generalize from selected highlights.
- [ ] Review errors with the owner before changing thresholds or activating real mappings. Ask Tracker for documented effective bounds on contested seats and chair handoffs where needed. Decide whether reviewed observed identities can ever be released. Until then require effective terms.

### Evidence to preserve

- Saved 2025-01-10 HB 121 audio covers [125000,12123000) ms. Normalized timestamps already include the offset. 1,645 turns, 70 anonymous labels, 11 zero-width turns. Labels are not a person count. Baseline rules-2 proposed names on 431 turns. Senate floor SB 63 held-out sample has 13 turns and no baseline names.
- Baseline run IDs are `cfc15e2a92e8def37aa50e4906faf6ddd33321b2b850e39e648415ff9104df08` and `0ccc631e4648f58557f94ecf0238839d4ed26a39d7213944d28a7ffa1adb83a9`. Private files live in .state/benchmark/attribution. Previous transcription flags do not establish speaker identity.
- Keep new ASR jobs, vendor calls, voice identification, F7 LLM experiments and public release deferred. Summarization comes later. Preserve quote links and invalidate named derivatives on mapping changes.

### Current replay · rules-3

The [offline replay instructions](docs/speaker-attribution.md#bundled-tracker-handoff) regenerate both pairs of pages and print the current paths. Open the generated independent HTML first. Nothing needs to be dropped into it. The local snapshot ID is `bb8640e485532247447b60deb97ad050bd7eff9e1a39b3d2f45866b2c8e6cf63`.

| Run in .state/benchmark/attribution/worksheets | Roster leads | Proposed turns |
| --- | --- | --- |
| Judiciary `5f7161281ac68d08df14786b2a49c1fcc10529a82af7c486dd76249c184e9c15` | 13 clusters | 431 / 1,645 |
| Senate `77df539590aafdd0d629d60422e9afaa37a8bd0d13a81a451fb246d78355652d` | 1 cluster | 0 / 13 |

The number of proposed turns was unchanged. The hearing also has 34 spelling suggestions and two ambiguous clusters. Review proposals are private. The report's corrected_turns contains individually approved reading copies only. Current accuracy and reviewer time are unknown.

## After Capitol Tracker deploys

- [ ] Owner supplied the future site base `http://projects.montanafreepress.org/capitol-tracker-2027`. It is not live. Use bundled files only. Do not probe, configure credentials or enable a schedule now.
- [ ] Confirm the actual private export path, HTTPS and authorization with Tracker. The site URL alone does not establish a private endpoint. The importer appends `reference/v1/sessions/3/latest.json` to reference_base. Confirm a direct HTTPS URL before sending a dedicated TRACKER_REFERENCE_TOKEN. Never forward TRANSCRIPT_API_TOKEN. A private file mirror also works.
- [ ] In development, verify hashes, session scope, coverage, ETags, unchanged objects and last-good fallback. Confirm 2027 staffing gaps with Tracker. Run status before serving to migrate. Compare the local demo with the deployed consumer, including pagination, rollback, withdrawal and private cache isolation.
- [ ] After sign-off, switch the configured source and explicitly enable refresh. Intended cadence is 20 minutes with coalesced missing-bill requests, daily upstream roster checks, stale roster after 24 hours and stale bills after two cycles. Keep historical runs pinned. No network activity during transcript reads.
- [ ] Separately agree on ASR budget, archive coverage, human editorial policy, downstream summaries and public release before expanding operations.

## Verification before commits

Run `uv run --locked pytest -q`, `uv run --locked ruff check src tests`, `uv run --locked ruff format --check src tests`, `uv run --locked mypy src --check-untyped-defs` and `git diff --check`. Regenerate docs/openapi.json with `uv run --locked python -m meeting_media.openapi` if the API changes. Check staged files explicitly.
