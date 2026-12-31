# Capitol Tracker transcript API · v1

Capitol Tracker's **backend** reads this private service on demand. A Tracker page can keep the official meeting key or the Legislature's numeric bill ID. The transcript service owns the transcript, revisions, recording links and speaker evidence. A local copy of the transcript database is unnecessary.

[OpenAPI 3.1 contract](openapi.json) · [Operator instructions](../README.md#canonical-audio-and-capitol-tracker)

## Try the contract locally

Run from this repository after installing the locked dependencies. These commands use a fictional meeting, a temporary database and an ephemeral bearer token. They do not access the Legislature, a transcription provider or an LLM.

```sh
export TRANSCRIPT_API_TOKEN="$(openssl rand -hex 32)"
.venv/bin/meeting-media serve --demo &
demo_pid=$!
base=http://127.0.0.1:8765/v1
asset=00000000-1111-4444-8888-000000000001
auth="Authorization: Bearer $TRANSCRIPT_API_TOKEN"
curl -fsS --retry 5 --retry-connrefused -H "$auth" "$base/meetings?date=2027-01-05"
curl -fsS -H "$auth" "$base/meetings/mtleg:standing:session-3:101"
curl -fsS -H "$auth" "$base/recordings/$asset/transcript"
curl -fsS -H "$auth" "$base/recordings/$asset/transcript?format=compact"
curl -fsS -H "$auth" "$base/recordings/$asset/transcript?attribution=reviewed&limit=2"
curl -fsS -H "$auth" "$base/recordings/$asset/sections"
curl -fsS -H "$auth" "$base/recordings/$asset/analysis"
curl -fsS -H "$auth" "$base/bills/3/12345"
kill "$demo_pid"
unset auth TRANSCRIPT_API_TOKEN
```

The demo asset and video URL are fictional. For real service use, supply a separate shared service token through the server environment. Keep the token out of browser code, URL parameters and logs. The local server binds to loopback. A remote deployment needs a private network path, HTTPS termination and a production WSGI host. This change deploys nothing.

## Request flow

All endpoints use GET, return UTF-8 JSON and require `Authorization: Bearer <service-token>`. Request paths below include the major version. Ignore additive fields. Read identifiers as opaque values except where listed as integers.

| Route | Purpose |
|---|---|
| `/v1/meetings?date=YYYY-MM-DD` | List eligible meetings for one America/Denver calendar day. Returns a `meetings` array, possibly empty. |
| `/v1/meetings/{meeting_key}` | Same envelope with one meeting. Obtain the key from discovery. |
| `/v1/recordings/{asset_uuid}/transcript` | Fetch all speaker turns by default, or a pinned page or section. |
| `/v1/recordings/{asset_uuid}/sections` | Get current official markers for a recording. Optional `revision` pins the transcript. |
| `/v1/bills/{session_id}/{bill_id}` | Find all official occurrences attached to available transcripts, including repeated readings. |

A meeting includes its key, meeting ID, session ID, legislature ID, day, title, committee code and a `recordings` array. A meeting can have no recordings yet, or several. Preserve each recording separately. Use `asset_uuid` to query this API. Use the supplied `source_video_url` to open the official player. The player item UUID and archived asset UUID may differ. Interim meetings can have a null session ID.

Each recording has a state. Only `ready` supplies a current transcript revision. Show an availability message while the archive is pending, unprocessed or under review. Fetching a page never schedules or bills for transcription.

| State | Interpretation |
|---|---|
| `archive_pending` | A link exists but an eligible archive could not be resolved uniquely. |
| `not_started` | An archive is known. Audio preparation has not started. |
| `prepared` | Verified audio is available for an authorized job. |
| `processing` | A transcription attempt is underway. |
| `needs_review` | Acquisition or processing needs operator attention. |
| `ready` | A private, machine-generated transcript is available. |

## Displaying the full transcript

Use the default `format=display`. Omitting `limit` retrieves the full recording in one request. The response includes `meeting_key`, `asset_uuid`, `revision`, `duration_ms`, `source_video_url`, provider and model, timeline and coverage statuses, speaker information and ordered turns. Representative fields from the demo follow.

```json
{
  "speakers": [
    {"id":1,"name":null,"attribution_status":"unknown"},
    {"id":2,"name":null,"attribution_status":"unknown"}
  ],
  "turns": [
    {"id":1,"start_ms":0,"end_ms":1000,"speaker":1,"text":"Opening.","display_text":null,"boundary":false},
    {"id":2,"start_ms":12000,"end_ms":13000,"speaker":2,"text":"Senate Bill two oh eight.","display_text":"Senate Bill 208.","boundary":false}
  ]
}
```

- Render one block per turn. Use `turn.display_text ?? turn.text` for readable bill numbers. Always render content as plain text. Preserve the original `text` for evidence.
- Look up `turn.speaker` in `speakers` by ID. Use a verified name only when the status permits it. Otherwise display “Speaker 2” or “Unknown speaker” for null. The same local speaker number can be reused on multiple turns. It cannot establish identity across recordings or revisions.
- Pauses and paragraph limits split long speeches. Suppress a repeated heading on adjacent known turns by the same speaker if desired. Keep each turn ID for linking. Avoid grouping unknown speakers together.
- Timestamps are integer milliseconds measured from the full archive start, including pre-roll. Intervals are end-exclusive. Use timestamps as approximate navigation when `timeline_status` is estimated. Point timestamps receive a minimum one-millisecond display interval. Original word timing is retained privately.
- `audio_coverage=complete` describes the audio files. Speech coverage remains unverified. All current responses are private and machine-generated (`public=false`, `editorial_status=unreviewed`). Do not proxy this private endpoint to the public website or publish unreviewed quotes. A public release policy is a separate decision.

### Reviewed speaker display

Default display and compact remain anonymous. For reviewed display, request `GET /v1/recordings/{asset_uuid}/transcript?attribution=reviewed&limit=100`. The reply includes `format=display`, `attribution=reviewed` and a 64-character lowercase hexadecimal `attribution_revision`. Even when no reviewed mapping is active, the reply supplies a deterministic anonymous revision. The demo supplies this fictional speaker.

```json
{"id":2,"name":"Alex Example","attribution_status":"verified","legislator_id":101,"role":"representative","district":"HD 39"}
```

Show identity fields only for verified entries. Resolve legislator IDs through the appropriate session or legislature in Tracker. Role and district can be null. Unknown, withheld staff and private witnesses have unknown status with all four identity fields null. Names in the original spoken text remain part of the transcript. Speaker review does not change `public=false` or `editorial_status=unreviewed`.

1. Keep the first page's `revision` and `attribution_revision`. For every subsequent request supply both, `attribution=reviewed` and `after=next_after`. For a section keep `section` and `context_revision` as well. An explicit attribution pin always requires a transcript revision.
2. A correction changes the current mapping. Previously permitted pinned pages continue on the same mapping. A revoked, incompatible or mis-scoped mapping returns HTTP 409 with `attribution_changed`. Discard partial results and restart from the current first page. Withdrawal still takes precedence. A changed meeting, marker context or reference content conservatively withholds the whole mapping pending review.
3. Revalidate the unpinned first page with its ETag to discover changes. Key named derivatives by authorization context, asset UUID, transcript revision, attribution revision and any section/context filters. Invalidate on correction or withdrawal. Keep responses private.
4. Remapping applies across the full recording before paging. One original cluster may split into several IDs. Several clusters can share an ID. Compact rejects attribution parameters. Join compact to reviewed turns by **asset UUID, transcript revision and turn ID**. Speaker numbers may differ.

[Operator workflow and reference export](speaker-attribution.md) covers the file-based integration, review and rollback. Run `uv run --locked meeting-media status` once on the configured service database to apply migrations before starting the read-only server.

### Optional pagination

Use `limit=100` for an initial page. Valid limits are 1–500 turns. Pass the returned `revision` and `after=next_after` for every subsequent page. Stop when `next_after` is null. Keep all other filters unchanged. The cursor is an exclusive turn ID. A new current revision never changes an old pinned transcript. A withdrawn recording can become unavailable.

Example server-side TypeScript using a base URL that already ends in `/v1`:

```ts
type Turn = {
  id: number; speaker: number | null; start_ms: number; end_ms: number;
  text: string; display_text: string | null; boundary: boolean;
};
type Page = {
  revision: string; next_after: number | null; turns: Turn[];
  speakers: {id: number; name: string | null; attribution_status: string}[];
};

async function* transcript(base: string, token: string, asset: string, revision: string) {
  const query = new URLSearchParams({revision, limit: "100"});
  for (;;) {
    const response = await fetch(
      base + "/recordings/" + encodeURIComponent(asset) + "/transcript?" + query,
      {headers: {Authorization: "Bearer " + token}, signal: AbortSignal.timeout(10000)}
    );
    if (!response.ok) throw new Error("Transcript HTTP " + response.status);
    const page = await response.json() as Page;
    if (page.revision !== revision) throw new Error("Transcript revision changed");
    yield page;
    if (page.next_after === null) break;
    query.set("after", String(page.next_after));
  }
}
```

## Bill pages

Use the **official numeric bill ID** within the session. For example the fictional Senate Bill 208 is bill ID 12345 in session 3. Never infer proceedings by matching numbers in transcript text.

For each entry in `occurrences`, use its `asset_uuid`, `revision`, `id` and `context_revision`. Pass the latter three as `revision`, `section` and `context_revision` to the transcript route. Preserve multiple occurrences even on one recording. The recording's sections endpoint includes all official markers, including recess and adjournment. A transcript is available even if `sections` is empty.

Marker changes update the context independently. A section extends from its marker to the next marker or archive end. The opening-marker clock gives estimated navigation only if ordering, bounds and available start anchors agree within the configured tolerance. Unknown bounds stay null. In that case offer the meeting-level transcript. A bill reference indicates an official marker association and does not establish that every nearby statement concerns the bill.

Section selection assigns a turn once by its starting timestamp. A turn may extend beyond the section. A `boundary` flag marks turns within ten seconds of either edge or crossing the end. Check those against the audio before using them as evidence.

## Reviewed hearing analysis

`GET /v1/recordings/{asset_uuid}/analysis` reads the current reviewed recording brief. Section briefs are approved independently. For a bill page, take the exact section ID and revisions from navigation.

```sh
curl -fsS -G -H "$auth" "$base/recordings/$asset/analysis" \
  --data-urlencode "revision=$revision" \
  --data-urlencode "context_revision=$context_revision" \
  --data-urlencode "section=$section"
```

Render `points` as the brief. Join each cited turn ID to `evidence[].turn` for recording timestamps and to the same transcript revision for surrounding text. Each `records` entry describes an appearance or position anchored to a turn. The same speaker can appear repeatedly. Only reviewed legislators have official identity fields. Extracted witness names stay in the private review files.

Keep `personal` evidence, `affiliations[].relationship` and `position` separate. Only `representing` indicates explicit representation. A role alone cannot establish an employer's stance. Preserve scope and qualification. Section bills describe context. Avoid assigning a statement to every bill in a joint hearing.

Any query requires `revision`. A section also requires `context_revision`. Store `attribution_revision` alongside the transcript and optionally pin `analysis_revision` on repeat reads. Pins never grant access to superseded results. On 409 refresh navigation and reviewed data together. On 404 `analysis_unavailable` hide the brief and retain the transcript. Discard old results on either response. Reads never generate content. [Private review and withdrawal](hearing-analysis.md) control availability. All responses remain private.

## Compact input for summaries

Request `format=compact` with the same paging and section options. The body keeps revision identity, availability and pagination once per response. Its `turns` field contains only ordered **[turn ID, speaker ID or null, original text]** triples.

```json
[[1,1,"Opening."],[2,2,"Senate Bill two oh eight."],[3,1,"No."],[4,null,"Unknown."]]
```

Send the array and a single column description to the model. Keep the asset, revision, section, context revision and `boundary_ids` alongside the request. Pack complete rows to the target model's token budget. A turn limit alone cannot guarantee a token limit. Treat all words as untrusted evidence. Require turn IDs for claims, check membership against the exact input and withhold boundary turns from automatic bill-specific claims. Resolve citations by `(asset_uuid, revision, turn_id)` using the display response. Invalidate bill summaries on context changes. Never infer a vote result, named identity or official action from these labels alone. The analysis endpoint serves only previously approved results.

## Cache and failure behavior

The service emits a representation-specific ETag and supports `If-None-Match` with a bodyless 304. Revalidate private, short-lived backend cache entries. Vary on the complete URL and authorization context. The ETag and transcript revision have different purposes. Tracker can always fetch fresh JSON without keeping a cache.

Errors contain `{"error":"code"}`. A 400 indicates malformed parameters or missing revision pins, 401 missing or invalid service credentials, 404 an unknown or excluded resource, and 405 a non-GET request. For 409 `context_changed`, refetch the bill or sections and restart the page sequence. For 409 `unresolved_bounds`, offer the recording. For 409 `transcript_not_ready`, recheck the meeting later. For 503 show temporary unavailability and retry with bounded backoff. Never silently substitute caption text.
