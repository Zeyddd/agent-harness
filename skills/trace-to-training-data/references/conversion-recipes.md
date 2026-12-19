# Conversion recipes

Use these examples on reviewed inputs in an authorized workspace. The [local conversion example](conversion_example.py) uses plain text chat messages, a pass/fail verdict, and an explicit privacy check supplied by the caller. It returns trainer rows and provenance separately. It does not load production data, make model calls or train a model.

## Graded trajectory to SFT

Input with a recorded passing verdict:

```json
{"task_id":"summarize-1","trace_id":"a1","run_id":"fixture-1","source_split":"candidate","messages":[{"role":"user","content":"Summarize the report."},{"role":"assistant","content":"The retry change caused the outage."}],"verdict":"pass","grader":{"id":"summary-rubric","evidence":"fixture-1/a1"}}
```

Output:

```json
{"messages":[{"role":"user","content":"Summarize the report."},{"role":"assistant","content":"The retry change caused the outage."}]}
```

The row's sidecar holds its fingerprint and original source identity, split and grader evidence. A failing outcome with a high optional reward remains ineligible for ordinary SFT. If comparable rewards serve a specific curation goal, rank only accepted rows and document that choice.

## Validated correction to SFT

Attach the corrected content to the original failing trace with explicit acceptance and an addressable review record:

```json
{"content":"The retry change caused the outage.","verdict":"pass","review":{"id":"reviewer-07","evidence":"review-341"}}
```

The accepted correction replaces the final assistant message. The sidecar preserves the failing original verdict and identifies the review of the corrected response. A correction with a missing decision, unattributed review or inadequate privacy check yields no training row.

## Reviewed trajectories to a DPO pair

Pair the trace above with another trace of the same task and identical prompt and conversation history, a distinct assistant response, and a supported failing verdict. For conversational DPO:

```json
{"prompt":[{"role":"user","content":"Summarize the report."}],"chosen":[{"role":"assistant","content":"The retry change caused the outage."}],"rejected":[{"role":"assistant","content":"The report is about office hours."}]}
```

Keep both decisions and sources in the sidecar. Omit pairs with the same available verdict, different prompts, or identical final responses. If a separately validated preference rubric supports more cases, document the comparison and omit tied or weak evidence. Choose the actual trainer format when several are available. [TRL dataset formats](https://huggingface.co/docs/trl/en/dataset_formats).

## Privacy, holdout and deduplication

Supply the union of the held-out task IDs, and check eligible candidate prompts for near-duplicates against protected splits before calling these examples. Supply a callable that returns an approved trainer row or `None` if it cannot establish safety, after any permitted redaction. It must retain the selected training label and output shape. Review sidecar identifiers and evidence for sensitive values separately before export. The helper fingerprints the final row to compare with `seen`, which should already include the exact fingerprints of existing trainer rows, and adds the fingerprint only for accepted output. Validate near-duplicates where exact matching alone is insufficient. Keep redaction and holdout failure counts without raw candidate text.
