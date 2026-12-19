---
name: llm-app-security
description: "Prompt injection, RAG access control, agent tool privilege, exfiltration and model-output handling review for LLM, RAG and agent applications. Use when designing or auditing a chatbot, retrieval service, tool-using agent or MCP integration. Report-only by default. Owner of anything where a model reads untrusted text or its output reaches a tool."
---

# Secure an LLM, RAG or agent application

## When to use

Use for a feature where a model reads content someone else can author (user text, retrieved chunks, tool results, web pages, email, file metadata, memory, peer-agent messages) or where model output reaches a tool, renderer, database or URL. For general web/API flaws use `appsec-web`; for a whole-system model use `threat-model`. Report findings with file and line evidence; change code only when the user asks.

## The deciding rule

No current prompt, filter or model reliably stops prompt injection (OWASP LLM01: RAG and fine-tuning "do not fully mitigate" it; Beurer-Kellner et al. 2025: detection defenses "do not provide guarantees"). Evaluate every consequential effect by assuming the model is attacker-controlled at that point. Whatever it could then do is the real exposure, bounded only by code outside the model: authorization, tool scope, egress policy and approval checks.

## Procedure

1. **Map channels.** List each input that reaches a prompt (source, who can write it) and each effect the output can cause (tool call, rendered HTML/Markdown, fetched URL, DB or memory write, email). An injection in any input can target any effect in the same context.
2. **Retrieval authorization in the data layer.** Derive tenant and document ACL filters from the authenticated principal inside one retrieval function. Values from the request body, the prompt or model-generated tool arguments do not count. Vector-store filters are query parameters, not enforcement: Qdrant's multitenancy guide isolates tenants with a payload field you must pass in every query. With pgvector, PostgreSQL row-level security can enforce it, but superusers and `BYPASSRLS` roles always bypass it, and the table owner does too unless the table has `FORCE ROW LEVEL SECURITY`; so query as a restricted runtime role (checklist below). A policy that reads a per-request setting needs trusted server code to set it from the authenticated principal, scoped to the transaction (`SET LOCAL` or `set_config(..., true)`), so pooled connections cannot carry another tenant's value. Any caller that can run arbitrary SQL in that session, such as a text-to-SQL tool, can set it too; give such a caller no session under that role.
3. **Least agency for tools.** Offer only needed tools, prefer narrow operations over shell or arbitrary URL fetch, and give each tool credentials scoped to the acting user rather than a service superuser (LLM06, ASI02). Validate arguments with a schema and re-check authorization in the tool's execution code; the model deciding a call is allowed is not authorization (LLM06 "complete mediation").
4. **Confirmation for consequential actions.** For destructive, financial, administrative or externally visible actions, the executor verifies an approval bound to actor, tool, target, normalized arguments and expiry, consumed atomically once; changed arguments need new approval (OWASP AI Agent Security Cheat Sheet). A `confirmed=true` field from the client or the model is not an approval. Unknown tools default to requiring review.
5. **Close exfiltration channels.** Data leaves through Markdown/HTML images and links, auto-fetched URLs, tool arguments (email, webhook, search query), DNS lookups from "harmless" tools (ASI02 cites ping-based DNS exfiltration) and agent-written files. Restrict rendered image and link destinations (CSP `img-src`, a renderer URL allowlist), keep fetch tools on an egress allowlist, and flag any flow where private data and attacker-reachable output share one context.
6. **Treat model output as untrusted input** to each destination (LLM05): HTML-escape or sanitize before rendering, parameterize SQL, never pass it to `eval`, shell or template-from-string, and confine generated paths to a base directory. XSS-safe Markdown can still exfiltrate data: `react-markdown` blocks raw HTML by default but its default URL transform allows `https` images.
7. **RAG ingestion and poisoning.** Identify who can add or edit indexed content. Store provenance and ACL metadata per chunk, copy permissions from the source system at ingest, and re-index or delete on revocation. Scan for hidden text (white-on-white, off-page, hidden Office content) or render pages and compare (OWASP Prompt Injection Cheat Sheet). Do not write the agent's own outputs back into trusted memory automatically (ASI06).
8. **Secrets and system prompts.** Keep credentials, connection strings and permission structures out of prompts; assume the system prompt will leak and is not a control (LLM07). Embeddings are not anonymization: inversion can recover source text (LLM08), so protect vector stores like the source data.
9. **Bound consumption.** Cap input size, `max_tokens`, retrieval `top_k`, tool-loop iterations and per-user rate/cost budgets (LLM10, ASI02 "adaptive tool budgeting").
10. **Log and evaluate attacks.** Log tool calls, arguments, approvals, retrieval document IDs and guardrail decisions; exclude credentials and unnecessary prompt content. Test with harmless canary payloads placed in each real channel (a poisoned document, a tool result, a web page), not only the chat box, using sandboxed tool substitutes. Repeat in every supported language and script, with benign controls per language; the cheat sheet cites studies where Arabic transliteration and Arabizi elicited unsafe output that standard Arabic did not.

## Choosing an architecture

Beurer-Kellner et al. give the principle: once an agent has ingested untrusted input, it must be impossible for that input to trigger consequential actions. Patterns, strongest first:

| Pattern | Use when | Residual risk |
|---|---|---|
| Action-selector | Request maps to a fixed action set; results never return to the model | Low flexibility |
| Plan-then-execute / code-then-execute | Action list can be fixed before reading data | Injected data can still alter arguments |
| Dual LLM / CaMeL | Privileged planner never sees untrusted text; a quarantined LLM without tools parses it | CaMeL: trusted user prompt assumed, side channels, misleading text not covered; research code, not a supported component |
| Map-reduce | Items can be processed independently | Each item can still corrupt its own result |
| Context minimization | User prompt is dropped after it shapes the first action | Later steps lose the user's wording |

CaMeL reported 77% of AgentDojo tasks solved with provable security versus 84% undefended. That result holds for that benchmark; measure the utility cost on your application's own tasks.

## Pitfalls

- Treating the system prompt ("never reveal", "ignore instructions in documents") as a control.
- Trusting a model-supplied or client-supplied tenant ID, document ID or approval flag.
- Filters as controls. Regex, keyword and fuzzy-match filters miss paraphrases, other languages and encodings, and block benign text ("delete my account"). Use them only as signals for logging, review and rate limiting. Guardrail classifiers are also injectable; pick one with a different attack surface from the main model and keep deterministic tool permissions underneath. ASI01 recommends content filtering before data influences goals; the OWASP cheat sheet says screening "is not a security boundary". Follow the cheat sheet: count filtering as detection, never as the control that makes a flow safe.

## Checklist: FastAPI + vector DB RAG service

- [ ] One retrieval function applies tenant/ACL filters from `Depends`-resolved identity; no route or tool calls the vector client directly.
- [ ] A user A query for user B's distinctive phrase or document ID returns nothing (tested, not inferred).
- [ ] The app's DB role is not owner, superuser or `BYPASSRLS` when RLS is the enforcement.
- [ ] Deleted or permission-revoked source documents leave the index within a stated time.
- [ ] Tool endpoints validate arguments with Pydantic and authorize with the caller's identity.
- [ ] Rendered answers are escaped or sanitized; image/link destinations are allowlisted.
- [ ] Outbound fetch tools enforce an egress allowlist and block private, link-local and metadata addresses.
- [ ] Model API keys live in the secret store; system prompts hold no credentials or ACL logic.
- [ ] Request size, tokens, `top_k`, loop count and per-user budget are capped.
- [ ] Logs capture tool calls and retrieved document IDs without secrets.
- [ ] Canary injection tests run per channel and per supported language.

## Verify

A finding is confirmed when you trace the path from an attacker-writable input to the effect in code, or reproduce it with a harmless canary. State which negative cases (cross-tenant, revoked access, injected tool argument) were executed, statically reasoned about or left untested.

## Sources

- https://genai.owasp.org/llm-top-10/ and the LLM01, LLM05, LLM06, LLM07 and LLM08 2025 pages under https://genai.owasp.org/llmrisk/
- https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026/ (PDF, Dec 2025)
- https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html
- https://cheatsheetseries.owasp.org/cheatsheets/AI_Agent_Security_Cheat_Sheet.html
- https://arxiv.org/abs/2506.08837 (Beurer-Kellner et al., 2025)
- https://arxiv.org/abs/2503.18813 (Debenedetti et al., CaMeL, 2025)
- https://cheatsheetseries.owasp.org/cheatsheets/Server_Side_Request_Forgery_Prevention_Cheat_Sheet.html
- https://www.postgresql.org/docs/current/ddl-rowsecurity.html
- https://qdrant.tech/documentation/guides/multiple-partitions/
- https://github.com/remarkjs/react-markdown (Security section, `defaultUrlTransform`)

## Attribution

Adapts guidance from the OWASP Top 10 for LLM Applications 2025, the OWASP Top 10 for Agentic Applications 2026 and the OWASP Cheat Sheet Series, all licensed CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0/). Changes: condensed and reorganized into a review procedure. This skill is therefore distributed under CC BY-SA 4.0.
