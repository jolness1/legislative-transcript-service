# Private speaker review

Run from the repository root. Only an explicit HTTPS sync contacts Tracker. No transcription, external scripts, scheduler or API writes are involved. Keep every worksheet, report and downloaded JSON under ignored `.state/`. The generated HTML opens directly with the audio in place. Never distribute these files. The templates in src are not runnable worksheets.

## Existing hearing

```sh
mm() { uv run --locked meeting-media attribution "$@"; }
job=.state/benchmark/runs/244081e9a83d2c8fc8a17e4130ebd5fca544cf86ddf380d91b6a189e9c0548fc
run=$(mm propose --benchmark --job-path "$job")
mm worksheet "$run" --benchmark
mm report "$run" --benchmark
floor=$(mm propose --benchmark --floor)
mm worksheet "$floor" --benchmark
```

The first command checks the House Judiciary HB 121 selection, Scribe v3 response, normalization and audio checksums. Recording times already include the 125000 ms start. Playback subtracts that origin once. The held-out Senate floor excerpt starts at 714000 ms. Neither sample has an assumed numeric bill ID. Missing private files stop the command. The isolated database is `.state/benchmark/attribution/media.sqlite`.

Open independent.html first. Use Early, Middle and Late, or play individual numbered turns. Select only turns you checked. Give one recurring person the same private code across clusters. Different voices need different codes even inside one cluster. Supply a name and class only when independently known. Use an exclusion reason for unusable audio. Leave unassessed turns blank. Save progress downloads JSON. Resume JSON loads it into the same mode and version. Preserve original files. Compatible independent JSON has this shape.

```json
{"version":1,"run":"<run hash>","labels":[{"turn":1,"person":"P1","kind":"legislator","name":"Alex Example"},{"turn":2,"person":"P2"}]}
```

Use a typed identity such as `legislator:3:101` in the optional identity field when independently established. For another frozen run, check identical asset, revision, normalized digest and turn ranges before copying labels to a new file with that run hash. Never treat ASR labels, caption corrections or selected highlights as independent names.

```sh
dir=.state/benchmark/attribution
mm report "$run" --benchmark --labels "$dir/independent-labels.json" --output "$dir/independent-report.json"
mm worksheet "$run" --benchmark --assisted
mm import "$dir/speaker-decisions.json" --benchmark
mm worksheet "$run" --benchmark --assisted
mm report "$run" --benchmark --labels "$dir/independent-labels.json" --output "$dir/reviewed-report.json"
```

Save each download at the indicated path or substitute its actual location. Generated files are never overwritten with different content. Assistance exposes evidence and suggestions. Review introductions and contradictions before using Select cluster. Confirm requires the proposed identity. Correct can select a roster ID or add a private name. Split selects part of a cluster. Link keeps selections across clusters. Reusing a typed identity also groups those turns. Reject leaves the selection unknown. Mixed withholds the entire turn. Optional mixed words are a half-open source word index pair. Undo supersedes the previous imported decision on the selection. Remove handles pending edits. Select claim records testimony separately for each occurrence, organization, capacity, scope, stance, name or spelling. Corrections use personal, organization or unknown for capacity, bill, amendment or unknown for scope, and support, opposition, conditional, mixed, informational or unknown for stance. Review time uses elapsed worksheet time between saves, including idle time.

Import checks the frozen run hash and previous review version in one transaction. A failed batch changes nothing. Regenerate assisted mode after imports. The report compares cumulative rules and human decisions separately. Whole-turn durations count each concurrent turn once. Anonymous segmentation contributes to merges and splits. Precision excludes turns without independent names or typed IDs. Unknown denominators produce null. People counts require independent person codes or typed IDs. Private errors include recording offsets. Coverage on a sample does not establish accuracy across a hearing.

## Reference and archive operations

```sh
uv run --locked meeting-media --config config/fixtures.toml attribution sync --local src/meeting_media --session 3
uv run --locked meeting-media --config config/fixtures.toml status
```

The packaged synthetic fixture lives at reference/v1/sessions/3 beneath the local root. Keep synthetic data confined to fixtures. For a real development archive set reference_base in the development TOML to Tracker's HTTPS base preceding reference/v1, and set TRACKER_REFERENCE_TOKEN to a dedicated read-only credential. The transcript bearer is never forwarded. An operator may check on a 20-minute cadence with reference_minutes configurable. No timer is installed.

```sh
mm sync --session 3 --due
uv run --locked meeting-media status
run=$(mm propose --asset "$asset")
mm worksheet "$run"
mm worksheet "$run" --assisted
version=$(mm import .state/development/speaker-decisions.json)
release=$(mm activate "$run" "$version")
mm revoke "$release" "Review withdrawn"
```

Set asset to the eligible archive UUID. Activation explicitly selects an imported version. Reactivate an earlier permitted version for rollback. Revocation permanently disables that release. Refresh requests from missing official bill IDs coalesce until sync. Stale bills lose sponsor weight after two cycles and roster roles lose weight after 24 hours. Daily unconditional manifest checks rely on Tracker for upstream observation times. Status distinguishes observations from successful local checks. Changed data require a new proposal. Reused groups have matching input dependencies. Recheck clusters are flagged in the report. Old decisions remain on their original run. Start new review for every new ASR revision.

For a dated historical export set mirror to the directory containing reference/v1 and pin explicitly. The benchmark never follows a current pointer.

```sh
snapshot=$(mm sync --benchmark --session 2 --local "$mirror")
run=$(mm propose --benchmark --snapshot "$snapshot")
mm worksheet "$run" --benchmark
```

Only effective terms can qualify for legislator display. Observed membership applies on its Montana observation day. Interim records require explicit legislature and nonstanding membership with a pinned snapshot. Committee roles and sponsorship can rank leads. Recognition needs a compatible reply and self-identification. Local witnesses require an introduction and matching spelling for a proposal. These English-language rules miss indirect introductions and cannot guarantee detection of shared microphones. Review conflicting spans manually. No rule verifies a name.
