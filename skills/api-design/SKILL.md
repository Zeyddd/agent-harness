---
name: api-design
description: "Use when designing or changing an HTTP contract, including endpoint compatibility, requests, responses, errors, status codes or pagination. Service internals go to backend-engineering."
metadata:
  origin: "ECC; user-owned Codex adaptation"
  source_commit: "ef648e01899ba3e8dc6371642deaaf64b4477775"
  source_url: "https://github.com/affaan-m/ECC/blob/ef648e01899ba3e8dc6371642deaaf64b4477775/skills/api-design/SKILL.md"
  source_sha256: "250e464413a13c0eb93cc73447b423df1f9aa8e4f80e5e68c41f895b2c33e352"
---

# API contracts that fit the project

Inspect existing routes, serializers/schemas, clients and contract tests. Define who calls this API, which resource/action it represents, authorization boundaries and compatibility expectations before choosing its shape. Keep the established URL, casing, versioning and response format unless a material contract change is agreed; no universal envelope is required.

Use method semantics deliberately: GET is safe, PUT replaces, PATCH updates according to its documented semantics, DELETE is idempotent in effect, and POST mutations need an explicit replay/idempotency policy when retries are possible. Do not infer retry safety from a generic HTTP client.

Choose appropriate status codes: 201 with Location for an identifiable created resource; 204 without a response body; 400/422 according to the validation contract; 401 for missing/invalid authentication; 403 for forbidden access; 404 where the visibility policy requires it; 409 for a state conflict; 429 for rate limits. Return stable machine-readable errors and useful field details without internal traces, secrets or sensitive resource existence.

For collection APIs, bound page size, allowlist filters/sorts and define stable ordering. Choose offset or cursor from the actual UI and workload; keyset cursors must include ordering tie-breakers and preserve the filter context. Define what concurrent inserts/updates mean. Do not promise constant-time pagination without query/index evidence.

Test serialized requests/responses, invalid input, object/tenant authorization, not-found/conflict cases and the affected compatibility contract. Document the changed contract in the existing authoritative API source. Preserve required rate limits and repository gates; do not launch a complete security audit merely because an endpoint changed.

Adapted from Affaan Mustafa / ECC at the pinned source above. Corrections and scope narrowing are local; see LICENSE for the upstream MIT notice.
