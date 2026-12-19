---
name: api-connector-builder
description: "Add or change an external-service connector/provider in a repository. Cover its real authentication, transport, mapping and registration boundaries using the existing integration architecture."
metadata:
  origin: "ECC; user-owned Codex adaptation"
  source_commit: "ef648e01899ba3e8dc6371642deaaf64b4477775"
  source_url: "https://github.com/affaan-m/ECC/blob/ef648e01899ba3e8dc6371642deaaf64b4477775/skills/api-connector-builder/SKILL.md"
  source_sha256: "00a0d01e234f213d343f0040bbebd56e042978768ce5bb7117776a75bd9547e8"
  version: "1.0.0"
disable-model-invocation: true
---

# Repository-native API connectors

Inspect representative current integrations and their callers; inspect enough to understand the house style, without requiring an arbitrary number. Identify the required operations and versions, configuration schema, credential source, auth lifecycle, transport, mapping, registration/discovery and existing test fixtures.

Build the smallest complete integration path that the repository expects. Reuse the existing client, error model and registry conventions. An extra adapter, cache or abstraction needs an actual responsibility; do not introduce a second integration architecture.

Check the vendor's current primary docs for authentication/scopes, pagination, payload limits, rate limits, webhooks and replay behavior relevant to the requested operations. Bound pagination and request timeouts. Retry only classified transient failures with a bounded policy; do not replay a non-idempotent write with an unknown outcome before reconciling its state. Preserve cancellation and useful redacted error context.

Never log or embed tokens or whole sensitive payloads. Request only needed scopes. Verify object/tenant boundaries and webhook signatures/replay protection where applicable. A connector task does not authorize sign-in, new paid providers or a live mutation beyond the user's scope.

Test configuration validation, request/response mapping, errors, exhausted pagination, rate limits and auth expiry at controlled boundaries. Exercise a representative end-to-end integration path when authorized and available. Include registration and existing docs/examples when required; a transport-only stub is incomplete if callers cannot discover/use it. Report any unavailable live validation.

Adapted from Affaan Mustafa / ECC at the pinned source above. Corrections and scope narrowing are local; see LICENSE for the upstream MIT notice.
