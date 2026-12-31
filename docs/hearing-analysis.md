# Private hearing analysis

Use the existing transcript and a frozen attribution run. Roster matching and reviewed mappings own legislator identity. The first model pass reads original turns grouped into estimated exchanges, plus verified legislator context and bill references. It extracts testimony, affiliations, positions and observations. The second pass writes a brief from those records and cited excerpts. Neither pass edits the transcript or speaker assignments.

## Replay the Judiciary HB 121 sample

From the project root with the original private benchmark state and cached replies present, run

```sh
run=2e0a16fcaf296725b656be875527a7eb7118a12e254100eccb0313e9b5649663
sample=5-6,39-41,61-63,100,131,217-218,314-316,347-348,431-432,473-474,502-504,560-561,613-615,626-627,643-644,695-697,850,855-856,865,917-921
draft=d9a7a63579f062d700743dfc91dc61be767c589fcf163d5f473b6520e653305f
.venv/bin/meeting-media analysis build "$run" --benchmark --section hearing-154 --sample "$sample" --model assistant-replay-v1
.venv/bin/meeting-media analysis evaluate "$draft" .state/benchmark/attribution/judiciary-reviewed-v2/labels.json --benchmark
```

Open the printed HTML path in place so the audio links work. This assistant-authored replay contains 45 selected turns, 16 records and five summary points. It exercises the workflow. It provides no estimate of automatic model accuracy or full hearing coverage. Of ten independently labeled turns, three were record anchors. Two extracted names and one separate provisional roster match agreed with the labels. Organization and position accuracy remain unmeasured.

## Run a model

Use a different model identifier for each experiment. To plan the full section without running inference, reuse the run above and omit the sample.

```sh
.venv/bin/meeting-media analysis build "$run" --benchmark --section hearing-154 --model local-test-v1
```

This writes 15 extraction requests covering 1,645 turns. For a local test, set GGUF to an existing instruction model file and install llama-completion on PATH. Start with the sample. Omit `--sample "$sample"` for the full section.

```sh
.venv/bin/meeting-media analysis build "$run" --benchmark --section hearing-154 --sample "$sample" --model local-test-v1 --gguf "${GGUF:?Set GGUF to a local model path}"
```

The offline runner includes the weights digest in the model identifier. Model context limits still apply. The service rejects synthesis inputs above 300,000 bytes. Select a smaller section if needed.

Alternatively, use `--generator /absolute/path/to/executable` with a trusted local adapter. It receives one request on stdin and returns one reply on stdout. It runs with your permissions and can see private evidence. Keep it offline. Without a runner the command writes pending requests and stops. Supply replies alongside requests and rerun the same command after each stage.

- Files live under `<state root>/analysis/<run>/` or `.state/benchmark/attribution/analysis/<run>/`. Keep all files private.
- Each `<id>.request.json` contains the model, stage, instructions, JSON schema, source hash and context. Echo its exact request ID and model in `<id>.reply.json`. Encode the schema result as a JSON string in `output`. An extraction abstention looks like `{"request_id":"<id>","model":"local-test-v1","output":"{\"records\":[]}" }`.
- Only completed, zero-cost replies are accepted. Matching cached replies are reused. Invalid evidence stops the build. Use a fresh model identifier for changed generator behavior.

## Review and release to the private API

For a regular archive set ASSET to an eligible recording UUID. Run from the configured environment.

```sh
run=$(.venv/bin/meeting-media attribution propose --asset "${ASSET:?Set ASSET}")
.venv/bin/meeting-media analysis build "$run" --model local-test-v1 --gguf "${GGUF:?Set GGUF}"
```

Add `--section` with a section ID for a scoped result. Check the resulting HTML against the linked audio. Verify who spoke, whether they spoke personally or represented an organization, which bill or amendment they addressed, conditions, outcomes and omissions. Check prose for names or sensitive details. Citation checks cannot establish meaning, and an exchange may contain several voices. Roster proposals are private leads. Correct source mappings through attribution review and rebuild when necessary.

Only after review, set DRAFT to the printed draft hash and REVIEWER to your name. Approval replaces the current result for that recording revision and scope. Samples, benchmarks and empty briefs cannot be approved.

```sh
.venv/bin/meeting-media analysis approve "${DRAFT:?Set DRAFT}" --reviewer "${REVIEWER:?Set REVIEWER}"
```

To remove an active result from [Tracker reads](capitol-tracker.md#reviewed-hearing-analysis), run

```sh
.venv/bin/meeting-media analysis withdraw "${DRAFT:?Set DRAFT}" --reviewer "${REVIEWER:?Set REVIEWER}"
```
