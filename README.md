# Legislative transcript service

This service discovers Montana legislative recordings and uses validated archive audio with ElevenLabs Scribe v3 for canonical private transcripts. Official captions remain available as diagnostics. Discovery and API requests never initiate transcription. No scheduler or public release is enabled.

[Capitol Tracker integration guide](docs/capitol-tracker.md) · [OpenAPI 3.1](docs/openapi.json) · [Private testimony extraction and summaries](docs/hearing-analysis.md)

## Local setup

Use Python 3.13 and uv. Run commands from the repository root so configuration, schemas, and local state resolve consistently.

```sh
uv sync --locked --python 3.13
uv run pytest -q
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy src --check-untyped-defs
uv run meeting-media --config config/fixtures.toml replay --bundle tests/fixtures/metadata.jsonl
```

Pytest disables network sockets. Tests use HTTPX mock transports and temporary SQLite databases. CI runs the suite on Python 3.12 and 3.13. Regenerate the proposed v1 schemas with `uv run python -m meeting_media.models`. The schemas describe interchange data. Publication policy and evidence checks still require later phases.

## Canonical audio and Capitol Tracker

Start the local synthetic API with the commands below. The demo uses a temporary database, no service data and no external network requests. Set the same bearer token in the Tracker backend when testing across processes.

```sh
export TRANSCRIPT_API_TOKEN="$(openssl rand -hex 32)"
uv run --locked meeting-media serve --demo
```

See the [integration guide](docs/capitol-tracker.md) for runnable requests. For existing private data run `uv run --locked meeting-media status` to apply local migrations, then omit `--demo`. Use the same global `--config` for both commands. The server binds to loopback and opens SQLite read-only. It is a local integration server. No Tracker repository or deployment changes are required for the demo.

### Operator workflow for future approved archives

After discovery, choose one eligible, officially linked archive asset UUID. Session 3 standing meetings and configured interim committees are eligible. Fixtures, 2025 recordings and the separate private benchmark ledger cannot become production transcripts. Discovery still runs metadata jobs only. To acquire the selected audio from the Legislature and inspect the offline plan, use the following commands from the same shell.

```sh
uv run --locked meeting-media canonical prepare "${ASSET_UUID:?Set an eligible archive UUID}"
uv run --locked meeting-media canonical run "$ASSET_UUID"
```

Preparation supports multiple space-separated asset UUIDs. It processes one archive at a time with per-archive transfer and time limits. Retry preparation to resume cached segments after transient failures. Inspect `status` for work states. Keep archive preparation separate from the provider decision.

**Paid operation, only after separate authorization.** Set ELEVENLABS_API_KEY privately, confirm vendor terms and limits, and choose the estimated maximum for this one recording. The provider can bill differently. Run only when ready to send the whole recording.

```sh
uv run --locked meeting-media canonical run "${ASSET_UUID:?Choose a prepared recording}" \
  --execute --confirm-account-limits --max-estimated-usd "${ASR_USD:?Set the approved budget}"
```

The environment's asr/jobs.sqlite records intent before POST. An uncertain, failed or partial attempt requires reconciliation. Never delete the ledger to retry. To verify and index an already completed response locally, use `uv run --locked meeting-media canonical recover "$ASSET_UUID"`. The registry checks the archive, configuration, raw response and normalized evidence before advancing the current revision. Keep the environment's SQLite databases, audio and ASR files together.

### Compatibility

Migration 003 adds archive manifests, work state, immutable ASR revisions, canonical pointers and independent marker snapshots. Legacy caption tables, JSON schemas and revision files retain their earlier meaning. Refresh official markers with the existing events workflow to populate new section indexes. The internal AudioManifest, ASRJob, AttributionEvidence and TranscriptRevision schemas are separate from the private v1 API response schemas. Raw hashes, vendor job IDs and word evidence remain internal. Regenerate the API contract with `uv run --locked python -m meeting_media.openapi`.

## Private replay

```sh
uv run meeting-media --config config/fixtures.toml replay --bundle research/raw/history.zip
uv run meeting-media --config config/fixtures.toml replay --bundle research/raw/live-2026-12-15.zip
uv run meeting-media --config config/fixtures.toml status
```

Pass each original collector ZIP directly. The loader verifies SHA-256 blob names, limits decompressed sizes, and reads metadata in capture order without extracting files. It preserves the request method, sanitized URL, canonical body, observation time, response status and sanitized JSON hash. Raw ZIPs remain the source of exact bytes. Keep research data private. The replay skips playlists, captions, event markers and derived indexes.

Each environment uses its own `.state/<environment>/media.sqlite` and content-addressed `blobs/`. Replay only works in fixtures. The 2025 standing meeting sample is limited to session 2, February 18–21. Fixture state records what the collector observed, including out-of-scope catalog entries and failed lookups. Replay never sends those requests.

## Read-only discovery

The following commands contact the Legislature's public metadata APIs. Discovery covers **one Montana calendar day**. Use development for manual testing.

```sh
uv run meeting-media --config config/development.toml discover --session-id 3 --from 2026-12-15
uv run meeting-media --config config/development.toml status
uv run meeting-media --config config/development.toml worker
```

Standing searches use session 3. Non-standing searches use the date and an explicit committee allowlist, initially IBC-A through IBC-F from the captured sample. December meetings retain their actual legislature ID and nullable official session. The default coverage begins December 14, 2026. The production configuration is isolated local state for the same read-only CLI. There is no deployment, recurring scheduler, paid provider or external write path.

The metadata worker drains runnable jobs and exits nonzero if unfinished jobs remain. Run it again after the retry delay or expired lease. Use `retry JOB_ID` followed by `worker` to reset a delayed or dead job manually. Jobs are unique per type, target, input revision and parameter hash. Each explicit discovery starts a new observation revision. Use one worker per environment. SQLite uses WAL and UTC timestamps. Use SQLite's online backup interface for an active database and preserve the blob directory with it.

### Interpreting results

- A successful item response without video after live creates an end candidate. HTTP failures and empty responses preserve the last known state.
- `archive_listed` means the source advertised an asset and HLS or subtitles. Caption availability, completeness and timing are unverified.
- `meeting_asset_links` stores official UUID associations. Join through `item_assets` by asset, since different listings can refer to the same asset. Count distinct assets. `candidates` contains unverified same-day committee matches. Canceled schedules and excluded items remain available for investigation.
- Catalog lookups require a dated Meeting title. Official links offer an independent path. The client uses page numbers as offsets, rejects repeated pages and records incomplete searches. Verify pagination against live endpoints before relying on full coverage.

## Offline verification

The two private captures yielded 103 historical and 36,463 live metadata observations, including 3,910 empty responses to the collector's placeholder requests. The replay recovered 98 historical and 15 pre-session schedules, four December 15 live-to-archive transitions, six live listings on December 16 and eight excluded test items. The historical Senate sound test had an underscore immediately after “Test”. The exclusion matcher handles that delimiter.

## Caption processing

Replay the same private collector ZIPs with the caption command. These commands only read stored responses. A complete file count describes the input files, not whether the captions contain every word or identify speakers accurately.

```sh
uv run meeting-media --config config/fixtures.toml captions --bundle research/raw/history.zip
uv run meeting-media --config config/fixtures.toml captions --bundle research/raw/live-2026-12-15.zip
```

The historical sample produced 90 complete standalone exports and 96,721 cues. The signed Senate Judiciary source uses the Legislature's /mc/ path and its standalone captions worked independently of the video child playlist. The live collector captured just nine subtitle files for each of seven eligible segmented archives. All seven exports remain partial. Valid empty WebVTT files are counted separately from fetch failures in the per-file evidence.

### Development pilot

These commands make real requests. Choose a dated item and its current archive asset from discovery. The development pilot checks that the item still reports that exact asset. For pre-session items it checks committee membership in the configured allowlist. To avoid unrelated downloads, ingestion is an explicit operation separate from metadata discovery.

```sh
uv run meeting-media pilot 1989416d-c9c5-40dd-acc7-845a41708808 3c29ac5e-2a84-4ee9-bfca-e3aac7df1836
uv run meeting-media pilot c4925f2f-cedf-416c-8149-9addd4008900 ea871d91-7fd9-480d-8b0b-419a73bf83ec
uv run meeting-media verify ASSET_UUID REVISION_HASH
uv run meeting-media probe ASSET_UUID REVISION_HASH
```

The caption path fetches no audio or video segments. It prefers an English standalone file, then an English HLS rendition. Four concurrent workers share an eight-request-per-second limit with a 256 MiB response budget per invocation. The client refuses redirects and unsupported encryption, byte ranges or initialization maps. Run the same pilot again to retry missing files. Unchanged finite playlists reuse valid cached files by sequence and checksum. A playlist change, missing segment, malformed cue or missing ENDLIST prevents a complete result. An access error or throttle stops new downloads. Respect the reported retry interval before running again.

Files live under `.state/<environment>/recordings/<asset>/revisions/<hash>/`. Each export includes `transcript.json`, `transcript.vtt` and `files.json`. Source caption bytes reside in `blobs/`. The per-file record preserves sequence, discontinuity epoch, nominal start and end, program date time, timestamp map and SHA-256 when available. The verifier checks the manifest revision, raw files, cues, rendering and stored checksum. The database indexes verified local files independently of the timeline confidence. Pilot run metrics are stored separately under `runs/`.

Times are recording-relative milliseconds. For each uninterrupted epoch, the first observed timestamp map anchors the candidate video clock at its playlist offset. Later MPEGTS values are unwrapped around predicted 90 kHz timestamps. Subtract LOCAL once. Preserve cues spanning boundaries and merge only exact timed duplicates with all source references. Program date time is diagnostic. There is no universal ten-second adjustment. Discontinuities or conflicting clocks require review. No transcript automatically receives verified timing.

The optional `probe` command requires FFprobe. It fetches the video playlist and up to four corresponding video segments, pipes samples to FFprobe in memory and writes `timing.json` locally. Review the first, middle and last selected cues by listening in the linked official player. Record actual speech onset and signed timing error before approving precise links. Clock agreement alone cannot establish caption-to-speech alignment. Production latency and transcript quality remain unverified.

### Pilot results, December 16, 2026

Cold runs against the December 15 public archives produced the following local exports.

| Committee | Duration | Parsed / expected | Empty files | Cues | Media GETs | Response bytes | Elapsed |
|---|---|---|---|---|---|---|---|
| General Government | 5h 30m | 1,980 / 1,980 | 430 | 3,447 | 1,983 | 882,714 | 251.870 s |
| Natural Resources | 7h 35m | 2,730 / 2,730 | 812 | 4,282 | 2,733 | 1,143,592 | 348.165 s |

Media traffic includes the master and two reads of the subtitle playlist. Each run also fetched one metadata item. The separately requested video probes are excluded from these totals. Elapsed time measures local acquisition and export of existing archives. Source readiness, end-to-publication latency and simultaneous meeting throughput remain untested.

FFprobe measured zero video PTS minus subtitle MPEGTS ticks at General Government sequences 0, 59, 1010 and 1961 and Natural Resources sequences 0, 20, 1371 and 2720. At all eight samples subtitle program date time preceded video program date time by ten seconds. General Government sequences 624 and 625 also exercised 33-bit wraparound. Both exports have zero failed files and zero detected clock conflicts. Timing remains estimated pending listening review.

Run `uv run meeting-media worksheet` after probing to generate `.state/development/listening.html`. Open the file in a browser and check the six candidate cues against the official players. Save the resulting JSON with the private evaluation records. The signed error is caption start minus observed speech onset, in milliseconds. An unclear cue can be marked in the notes. This worksheet does not change release status or transmit review results.

## Listening review and provisional exclusions

Keep the saved worksheet JSON in the private environment directory. Classify each sample as `speech`, `clipped`, `music`, `off_air` or `unclear`. Only speech with a measured onset contributes a timing error. A time entered for music does not establish the onset of a meeting utterance.

```sh
uv run meeting-media review .state/development/timing-review.json .state/development/timing-decisions.json
```

The decisions file is a JSON array. Each entry specifies `asset`, `revision`, a `samples` object mapping cue IDs to classifications and an `omit` array. Each omission specifies `first` (first omitted cue ID), `resume` (first retained cue ID, or null through the end), `reason` (waiting, recess, after_close or off_air) and `evidence` (a short rationale). The review command rejects mismatched revisions, invalid measurements, overlapping ranges and omissions containing reviewed speech or clipped speech.

Each selection creates a private directory under the source revision at `reviews/<hash>/`. It holds a provisional `proceedings.vtt`, retained `cues.json` and an audit record in `review.json`. Times and IDs remain on the full recording timeline. Sparse runs of at least two minutes near the edges or around a possible break are flagged as suggestions only. Quiet testimony, music and caption outages can look similar. The canonical transcript and raw captions remain unchanged.

The December 15 pilot review had two clear closing samples, one clipped introduction and three samples during music or waiting screens. The two usable caption delays were +4,252 and +4,270 ms. This sample does not justify a global correction. Spoken break announcements, the listening notes and the return to sustained conversation informed provisional intervals. No exact off-air boundary was verified. The source's reported 08:00–16:00 window was identical for both meetings and unsuitable for automatic trimming.

## Official event reconciliation

```sh
# Run after replay and captions for the same private history ZIP.
uv run meeting-media --config config/fixtures.toml events --bundle research/raw/history.zip
uv run meeting-media --config config/fixtures.toml event-worksheet
# Read-only requests for the current scope. Repeat when markers arrive.
uv run meeting-media refresh 2026-12-15 nonstanding
```

Refresh searches the scoped schedule, media links and index markers. An empty marker list leaves caption access intact. See `recordings/<asset>/events/<link-id>/current.json` for the current revision hash. The adjacent revision files preserve prior associations. Each occurrence uses official numeric bill cue points and a known session. Floor reading headings give context. A third-reading heading by itself adds no bills. Events retain the original wall time and candidate offsets based on the first marker and reported start. The original caption event files retain unresolved bounds. The private Tracker API derives separate estimated navigation for eligible audio transcripts when clock and ordering checks pass.

Historical replay recovered 747 official markers across 90 eligible recordings. On February 18, the House and Senate had 12 and 9 bill markers under second reading. House Agriculture included SB 79 and SB 80 after a recess. The February 20 Senate sound test was excluded. The December 15 pilot refresh returned no official markers for either pilot meeting.

Open `.state/fixtures/event-review.html` to evaluate nine historical markers against the official players. Save the form output as `.state/fixtures/event-review.json`. Positive error means the candidate offset occurs after the event. No approval or publication happens automatically.

## Reviewed marker divisions

```sh
uv run meeting-media --config config/fixtures.toml align .state/fixtures/event-review.json
```

The February 18 review covered nine markers in House Agriculture and both chambers. Absolute timing errors against player observations were as follows.

| Reference clock | All nine, median | All nine, maximum | Seven high-confidence samples, median |
|---|---:|---:|---:|
| First marker for the asset | 2 s | 10 s | 1 s |
| Reported media start | 58 s | 72 s | 57 s |

The HB 236 marker coincided with the gavel, ten seconds before the spoken introduction. The SB 79 review noted a spoken reference to House Bill 79. The official marker and numeric bill ID remain the association source. The samples use the observed time entered by the reviewer, including the two uncertain adjournments.

Open `.state/fixtures/sections.html` to read the 51 estimated sections, including 23 with bill references. The private alignment records live under each event link’s `alignment/<event revision>/` directory. A new event revision requires a matching review. The raw marker proposals remain unchanged.

For this historical evaluation, require an opening marker, a complete matching transcript, strictly increasing in-range offsets, at least two high-confidence measurements per recording, smaller median absolute error than reported start, and no observed error over ten seconds. These are provisional choices based on a small sample. Sections span the first-marker offset to the next marker or recording end. These boundaries aid navigation. They cannot establish that every intervening statement concerned the bill. A cue appears once by start time, and cues within ten seconds of either edge are excluded from bill evidence. Keep separate recess and adjournment sections. No automatic calibration is applied to unreviewed recordings or to December archives with pre-roll.

## Private passage evaluation

```sh
uv run meeting-media --config config/fixtures.toml evaluate .state/fixtures/drafts.json
```

The private pilot input contains 12 historical and eight pre-session passages with 16 assistant-written drafts and four abstentions. Each record includes the scope, player UUID, title, source selection and transcript revision, cue IDs, context hash, model label and structured draft. The command replays saved drafts locally. It checks revision and cue membership, interval bounds, structured bill references and output shape. It cannot prove a paraphrase accurate or detect every unsupported assertion in prose. No paid provider was called. Token use is unknown. The samples evaluate passage-level evidence and are not a production summary benchmark.

The command prints the path to a private HTML worksheet. Highlighted cues are the cited evidence. Compare each passage to playback and save the assessment file as `.state/fixtures/passage-review.json`. Every draft remains unreviewed until separate editorial action. No public output is enabled.

## Audio-first checkpoint 1

Use Python 3.13, uv, FFmpeg and FFprobe on macOS or Linux. On this checkout uv is available as `.bootstrap/bin/uv`. Run from the repository root. On macOS, Homebrew supplies both media tools with `brew install ffmpeg`. No credentials are required for public audio acquisition.

```sh
export PATH="$PWD/.bootstrap/bin:$PATH"
uv sync --locked --python 3.13
ffmpeg -version
ffprobe -version
uv run --locked meeting-media benchmark inventory
uv run --locked meeting-media audio plan --targets judiciary
uv run --locked meeting-media audio acquire --targets judiciary
uv run --locked meeting-media audio worksheet --targets judiciary
```

Inventory and plan are offline. The fixed private selections are `judiciary,senate,house,agriculture,government,resources`. Select one or a comma-separated subset. Judiciary is the owner-selected January 10 exception, meeting 97. Its official HB 121 marker and brief recess correspond to 00:02:05 and 03:22:03 using the first marker clock. Acquisition checks public schedule, link and item identity before downloading the entire archive. The owner-selected hearing is a separate benchmark interval.

Historical and interim artifacts live separately in ignored `.state/benchmark/` directories. One acquisition at a time shares the existing eight GET/s ceiling across four download slots. Limit per invocation is 12 GiB of media and 90 minutes of network time. Resume by repeating the command. Cached audio requires matching playlist, initialization and first segment hashes plus matching local hashes and segment identity. For possible upstream replacements behind unchanged playlists use `--fresh` to re-fetch every segment. No live room streams, encrypted playlists, byte ranges, multi-map or discontinuous media. Single-track fragmented MP4 and MPEG-TS are supported. Incompatible streams fail without advancing the current manifest. AAC is remuxed, other supported codecs are converted to FLAC. Open the printed alignment worksheet locally and check matching sounds in the video and audio at three positions. Keep timing estimated until reviewed.

### Private provider trials

Prepare verified audio first. These two commands are local and need no provider keys.

```sh
uv run --locked meeting-media benchmark prepare --targets judiciary --mode short
uv run --locked meeting-media benchmark plan --targets judiciary --mode short
```

Modes are `short` (90-second FLAC clips), `hearing` (Judiciary only, 125,000 through 12,123,000 ms end-exclusive) and `whole` (original complete extracted file). The same bytes are supplied to each selected provider, with no prompts, name matching or vocabulary add-ons. Each clip retains its original start time. Short trial labels cannot establish consistency across separate requests. Use hearing or whole for long-context tests.

Planning rates checked December 21, 2026. Confirm account-specific limits, retention, data use, credits, plan minimums and available concurrency before any paid run. The service submits serially. Estimates include diarization, count every requested second per channel, assume no discounts or free credits and exclude subscription charges and taxes. The local guard is per invocation, not a hard vendor cap. Unknown billed totals remain null. A repeated command includes prior jobs in its preflight estimate but never repeats their POSTs.

| Local provider and model | Planning USD per audio hour | Constraints and sources |
|---|---:|---|
| assemblyai / assemblyai-stt-3-7 | 0.23 | [Batch plus speaker labels](https://www.assemblyai.com/pricing), [automatic speaker count](https://www.assemblyai.com/docs/pre-recorded-audio/label-speakers), 2.2 GB upload, 10 hours |
| elevenlabs / scribe_v3 | 0.20 | [API price](https://elevenlabs.io/pricing/api), [automatic diarization](https://elevenlabs.io/docs/api-reference/speech-to-text/convert), local 3 GB and 10 hours |
| deepgram / nova-3 | 0.41 | [Allowance based on displayed promotional English rate and diarization](https://deepgram.com/pricing), not a confirmed batch quote. [Batch v2 diarizer](https://developers.deepgram.com/docs/diarization), [2 GB and 10-minute processing timeout](https://developers.deepgram.com/docs/pre-recorded-audio), local 10-hour input cap |

All three adapters accept mono or stereo as a single recording. No speaker range is forced. The historical ElevenLabs plan field speaker_cap of 32 is advisory. The automatic Judiciary run returned 70 distinct labels. No universal speaker ceiling was established for AssemblyAI or Deepgram batch. Use of a model family does not guarantee a fixed backend build. The raw response retains vendor metadata. See the model and settings in the dry run.

**Owner only, after reviewing the plan.** Supply the selected keys privately through ASSEMBLYAI_API_KEY, ELEVENLABS_API_KEY and DEEPGRAM_API_KEY. Set BENCHMARK_USD to your chosen maximum estimated spend. Never put API keys in arguments. Omitting `--execute` prints the plan.

```sh
uv run --locked meeting-media benchmark run --targets judiciary --mode short --providers assemblyai,elevenlabs,deepgram --execute --confirm-account-limits --max-estimated-usd "${BENCHMARK_USD:?Set your estimated budget first}"
```

The private jobs.sqlite ledger records intent before upload. Pending AssemblyAI jobs resume polling with the same command. Synchronous timeouts, crashes during submission and ambiguous acknowledgments require dashboard reconciliation. Failed, uncertain and partial jobs stop new submissions. Never clear the ledger to retry. Retain raw responses privately under runs/JOB, alongside normalized JSON, text and recording-relative VTT. Register known charges with `uv run --locked meeting-media benchmark billing JOB USD`. Neither ASR output nor inferred names change existing transcript revisions.

### Checkpoint 1 runbook

Use the default development config. Start with the ten short clips. Seven cover the crowded Judiciary hearing including its opening and close. Three cover the Senate passages identified in the caption review (SB 63, SB 208 and SB 236). The ten clips total 15 minutes per provider. The separate hearing test covers 3:19:58 per provider. The complete Judiciary archive includes additional business. The hearing's distinct speaker count is unverified.

```sh
export PATH="$PWD/.bootstrap/bin:$PATH"
uv sync --locked --python 3.13
uv run --locked meeting-media benchmark inventory
uv run --locked meeting-media benchmark workflow --targets judiciary,senate --mode short --acquire-missing
uv run --locked meeting-media benchmark workflow --targets judiciary --mode hearing
```

Only `--acquire-missing` allows workflow to fetch missing state archives. Omit it for offline use after acquisition. Run `audio acquire` to revalidate against the state. The workflow prints selected metadata, sample hashes, alignment pages, itemized estimates, and absolute paths for the worksheet, reports and diagnostic ZIP. In a preview the job table shows current status. The comparison page initially contains only available captions. Check audio alignment first. Wait for the selected providers to finish before annotating the comparison.

**Paid short trial, owner authorization required.** Check account terms, set the three keys privately and choose BENCHMARK_USD as described above. This command submits the selected audio to external services and generates the comparison. Reduce the provider list consistently across all steps if needed.

```sh
uv run --locked meeting-media benchmark workflow --targets judiciary,senate --mode short --providers assemblyai,elevenlabs,deepgram --execute --confirm-account-limits --max-estimated-usd "${BENCHMARK_USD:?Set your estimated budget first}"
```

Open the printed review.html in a local browser. Listen before using a draft. Use recording-relative milliseconds throughout, including in extracted clips. Correct every word and speaker change, assign a consistent anonymous human ID within each recording and mark uncertain speakers with ?. Choose Reviewed after listening and tagging a clip. Use Speech for a complete verbatim reference or No speech for verified silence. Leave untouched clips Pending or select Exclude with a reason. Mark unintelligible spans using the special line shown on the page. For each applicable critical field mark the worst outcome in the window. Count completely missed clauses and invented passages manually. Save annotations.json and use Resume to continue. Candidate letters are shuffled per window. Keep mapping.json private until review ends. The worksheet rejects changed candidates or offsets. Keep the original annotations file as the private reference.

```sh
uv run --locked meeting-media benchmark review --targets judiciary,senate --mode short
uv run --locked meeting-media benchmark report --targets judiciary,senate --mode short --annotations "$HOME/Downloads/annotations.json"
```

Compare report.md and report.json under .state/benchmark/comparisons. The preview has no human scores. Explicit flags count separately from reference scores even on drafts. The name field covers names spoken in the recording. The private reading.txt copy expands recognizable bill numbers and reveals the provider mapping. Raw transcripts and scoring inputs retain the spoken forms. Annotated output uses a separate directory keyed by the annotation hash. Inspect every material error. Treat a whole missed substantive sentence in the challenge set as a reason to hold. Prioritize deletions, critical fields and speaker merges ahead of speed and cost. Avoid ranking providers on unequal samples. Only diagnostics.zip is prepared for sharing. It contains selected IDs, hashes, model settings, numeric results, costs and job timing. Keep the other files private.

**Long trials require a new decision after short review.** Preview the hearing separately with the command above. For an approved long comparison replace `--targets judiciary,senate --mode short` in the paid and report commands with `--targets judiciary --mode hearing` and set a fresh budget. For a multi-room test, first preview selected full archives, for example with the following command after approving those source selections.

```sh
uv run --locked meeting-media benchmark workflow --targets government,resources --mode whole --acquire-missing
```

Use the same targets and mode for a separately budgeted paid run. The queue is serial. Use one invocation with all selected rooms ready locally to measure the backlog. Avoid simultaneous downloads. Historical acquisitions measure local readiness from acquisition start, leaving any delay between adjournment and archive appearance unknown. Transfer includes segment checks. Assembly includes final FFmpeg validation. Synchronous submit time includes upload and inference. Poll-based queue and inference times depend on observed transitions. Missing measurements remain null. Job wall time can include a pause before resuming.

#### How to read scores

- Short clips are targeted challenges. Hearing and whole runs reuse applicable challenges and add five non-overlapping random 60-second windows per input. The default seed is 42. Keep the same seed throughout a comparison. Include quiet or noisy windows in review. The small sample cannot establish population accuracy.
- Score each word, utterance or caption cue by onset in a half-open interval. Ignore onsets in marked inaudible spans. Inspect boundary effects, especially for delayed captions or utterance-only timing. CC is an optional diagnostic even when its file is complete. Speech coverage is unknown until listening.
- Case-fold, drop apostrophes and split on punctuation. No numeric equivalence rules. WER uses total substitutions, deletions and insertions divided by reference words. Deletion rate uses deletions alone. Silence has undefined standalone WER and its insertions contribute to the pooled edit count. JSON includes per-window edit positions and tokens, field counts, exclusions and sample sizes.
- Each job has its own label space. Compare sampled turn IDs against the cluster with most time overlap. Pair precision measures false merges through its complement. Split rate uses assigned same-person pairs. Recall also penalizes missing labels. Short turns last at most two seconds. Retention requires overlapping output, correct attribution requires the optimal overlap mapping. Timestamp error uses the absolute difference between human onset and first overlapping unit. These are proxies.
- Only fully labeled samples without gaps or unknown speakers get DER and minimum-permutation concatenated WER. DER uses active word or utterance spans, zero collar and includes overlap. Pauses inside human intervals can count as misses. Anonymous runs abstain on all names. Named precision is undefined and recall is zero only when verified reference turns exist. Names spoken in the text are scored separately.
- Report long-run label counts against a human estimate across the same interval. Never add short-clip label counts to infer distinct people. Check for forced merges above a provider limit.

Reproduce the offline checks with the following commands.

```sh
uv run --locked ruff check src tests
uv run --locked ruff format --check src tests
uv run --locked mypy src --check-untyped-defs
uv run --locked pytest -q
git diff --check
```

### Quick hearing review

Once all three long jobs are complete, generate the local listening page without submitting audio again.

```sh
uv run --locked meeting-media benchmark highlights
```

Open the printed highlights.html file directly in a browser. The audio excerpts are embedded. The first six clips take three minutes at normal speed. Four are chosen from challenge windows by text disagreement and speaker changes, and two come from the seeded random windows. Six more Judiciary clips are optional. This targeted review cannot estimate a hearing-wide error rate.

Play each clip once while comparing the shuffled columns. Drag over words, choose the type of error, optionally type the correction and save the flag. To mark speech a provider left out, pause where it belongs and press **Missing here** in that column. Click any word to replay. Speaker numbers are anonymous within each column and clip. The text preserves provider wording for comparison.

Use **Reviewed & next** after each clip. Finishing the first six downloads hearing-flags.json. **Save review** also works at any time. Keep the private JSON file and use **Resume from file** to continue. The page sends no edits to a server. Generate the private report from the saved flags with the same targets, providers and seed.

```sh
uv run --locked meeting-media benchmark highlights --annotations "$HOME/Downloads/hearing-flags.json"
```

The report recovers each provider, original words and recording timestamps from the matching job. Corrections stay separate from the original transcripts and are excluded from diagnostics.zip.

[Private speaker attribution](docs/speaker-attribution.md) covers reference snapshots, independent listening, assisted decisions, evaluation and versioned mappings.

[Working checklist](TODO.md) tracks the current speaker review, offline benchmarks and deployment decisions.
