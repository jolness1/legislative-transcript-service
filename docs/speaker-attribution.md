# Private speaker review

Run from the repository root. Only an explicit HTTPS sync contacts Tracker. No transcription, external scripts, scheduler or API writes are involved. Keep every worksheet, report and downloaded JSON under ignored `.state/`. The generated HTML opens directly with the audio in place. Never distribute these files. The templates in src are not runnable worksheets.

## Bundled Tracker handoff

Use this path for the current owner checkpoint. The directory is a private local input. Only the schema, synthetic reference bytes and invalid cases belong in version control. The site is offline. Keep the historical snapshot pinned even after deployment.

```sh
mm() { uv run --locked meeting-media attribution "$@"; }
dir=.state/benchmark/attribution
snap=$(mm sync --benchmark --session 2 --local reference-v1-handoff)
run=$(mm propose --benchmark --snapshot "$snap" --meeting-file reference-v1-handoff/meeting-97.json)
floor=$(mm propose --benchmark --floor --snapshot "$snap")
old=5f7161281ac68d08df14786b2a49c1fcc10529a82af7c486dd76249c184e9c15
old_floor=77df539590aafdd0d629d60422e9afaa37a8bd0d13a81a451fb246d78355652d
for id in "$run" "$floor"; do
  mm worksheet "$id" --benchmark
  mm worksheet "$id" --benchmark --assisted
done
mm report "$run" --benchmark --compare-to "$old" --labels "$dir/judiciary-reviewed-v2/labels.json" --output "$dir/$run-comparison.json"
mm report "$floor" --benchmark --compare-to "$old_floor" --output "$dir/$floor-comparison.json"
```

The hearing command uses the corrected owner labels. Omit --labels for coverage only. Comparison requires the earlier frozen runs in the same private ledger. Omit --compare-to and choose another output path on a fresh machine. The meeting supplement binds hearing 154 to HB 121 by session and ID. Its estimated bounds come from the selected clip. No meeting supplement applies to the floor sample. The roster includes session-wide leads even for people outside this committee. A matching observed role carries no proof of attendance. Observed-only identities remain ineligible for private API display.

Open the printed independent page first. Early, Middle and Late play short samples. Click a numbered turn to hear it in full before labeling. Save each recording's progress separately. After independent listening, open the assisted page. The quick buttons cover the whole cluster. Use checkboxes and the form for subsets. Review spelling previews an individual name change. It does not assign a speaker. Accepted spelling edits appear after import in the private report and a newly generated assisted worksheet. They do not alter API text. If an HTML template changes, the command prints a new filename to preserve the older page.

For example, save the hearing labels as independent-labels.json under the directory above. Compare identical labeled turns with the old run.

```sh
mm report "$run" --benchmark --compare-to "$old" --labels "$dir/independent-labels.json" --output "$dir/$run-labeled.json"
```

### Focused assisted review

The Organizations filter opens on exchanges with named organizations. Play the evidence and check the speaker’s own statement. A role such as attorney or director is separate from speaking on behalf of a named organization. A stance belongs to the speaker in that exchange. Confirm, edit or reject individual fields. Confirming a claimed name in a testimony card records the introduction only. Use the separate speaker buttons to assign turns. A blank or unknown stance needs independent evidence. Save progress downloads the decision batch.

The Legislators filter shows proposals and leads, including ambiguous seats. Play recognition and reply together. A matching district, a matching official sponsor, a compatible self-name and an explicit presenter statement can yield a private proposal. Neither a title nor a sound-alike address verifies anyone. Confirm only a checked subset when unsure. All exchanges includes unnamed intervals.

Rules-4 uses recording-local exchanges. A microphone label change, long pause, section boundary or recognition can end an exchange. A short time warning or a prompt to spell a surname may interrupt a witness without assigning that witness to the intervening chair turn. Introduction evidence can span up to three adjacent turns. No previous hearing establishes who is speaking, their current client, employment or lobbying status. Keep prior batches on the original run. Never change the run ID on an assisted download to import it into a new run.

The private report includes extracted and independently reviewed testimony fields, evidence offsets and proposed legislator leads. Compare by_class on the same reviewed turns. Earlier dispositions count clusters while current ones count exchanges. Do not compare those counts as people. Keep results on examples used to develop rules separate from held-out testing.

## Optional replay without reference data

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

Use a typed identity such as `legislator:3:101` in the optional identity field when independently established. The comparison command accepts independent labels from either run after checking the asset, revision, normalized digest and segmentation in memory. The original file stays untouched. Never treat ASR labels, caption corrections or selected highlights as independent names.

```sh
dir=.state/benchmark/attribution
mm report "$run" --benchmark --labels "$dir/independent-labels.json" --output "$dir/independent-report.json"
mm worksheet "$run" --benchmark --assisted
mm import "$dir/speaker-decisions.json" --benchmark
mm worksheet "$run" --benchmark --assisted
mm report "$run" --benchmark --labels "$dir/independent-labels.json" --output "$dir/reviewed-report.json"
```

Save each download at the indicated path or substitute its actual location. Generated files are never overwritten with different content. Assistance exposes evidence and suggestions. Review introductions and contradictions before using Select exchange. Confirm requires the proposed identity. Correct can select a roster ID or add a private name. Split selects part of an exchange. Link keeps selections across clusters. Reusing a typed identity also groups those turns. Reject leaves the selection unknown. Mixed withholds the entire turn. Optional mixed words are a half-open source word index pair. Undo supersedes the previous imported decision on the selection. Remove handles pending edits. Select claim records testimony separately for each occurrence, organization, capacity, scope, stance, name or spelling. Corrections use personal, organization, role or unknown for capacity, bill, amendment or unknown for scope, and support, opposition, conditional, mixed, informational or unknown for stance. Review time uses elapsed worksheet time between saves, including idle time.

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

Set asset to the eligible archive UUID. Activation explicitly selects an imported version. Reactivate an earlier permitted version for rollback. Revocation permanently disables that release. Refresh requests from missing official bill IDs coalesce until sync. Stale bills lose sponsor weight after two cycles and roster roles lose weight after 24 hours. Daily unconditional manifest checks rely on Tracker for upstream observation times. Status distinguishes observations from successful local checks. Changed data require a new proposal. Reused groups have matching input dependencies. Recheck exchanges are flagged in the report. Old decisions remain on their original run. Start new review for every new ASR revision.

For a dated historical export set mirror to the directory containing reference/v1 and pin explicitly. The benchmark never follows a current pointer.

```sh
snapshot=$(mm sync --benchmark --session 2 --local "$mirror")
run=$(mm propose --benchmark --snapshot "$snapshot")
mm worksheet "$run" --benchmark
```

Only effective terms can qualify for legislator display. Observed session membership supplies weak review context. Observed interim membership applies only on its Montana observation day. Interim records require explicit legislature and nonstanding membership with a pinned snapshot. Committee roles and sponsorship can rank leads. Recognition needs a compatible reply and self-identification. Local witnesses require an introduction and matching spelling for a proposal. These English-language rules miss indirect introductions and cannot guarantee detection of shared microphones. Review conflicting spans manually. No rule verifies a name.
