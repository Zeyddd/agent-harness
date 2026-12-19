---
name: threat-model
description: "Threat modeling grounded in a repository: trust boundaries, assets, attacker capabilities, abuse paths, likelihood x impact ranking and a Mermaid data-flow diagram, with LLM/agent and on-prem/air-gapped coverage. Use when asked to threat model a codebase, service or path. Report-only."
disable-model-invocation: true
---

# Threat model a repository

## When to use

Use when the user explicitly asks to threat model a repository or path, enumerate abuse paths or do AppSec threat modeling. Not for architecture summaries, ordinary code review (`appsec-web`) or a single changed boundary (`security-change-review`). Report-only: read code and configuration, ask questions, and produce the report. Change no code or configuration. Write a report file only where the user agrees, by default `<repo-or-dir-name>-threat-model.md`.

## Grounding rules

- Back every architectural claim with an evidence anchor: repo path plus symbol, config key or short snippet. Missing information becomes an explicit assumption and an open question, never an invented component, flow or control.
- Redact any secret you encounter; report only its presence and location.
- Keep runtime behavior separate from CI/build/dev tooling and from tests/examples.
- Keep attacker-, operator- and developer-controlled inputs separate. If a vulnerability class needs attacker control that real usage does not give, say so and downgrade.

## Procedure

1. **Collect context.** In-scope paths, intended usage, deployment model, internet exposure, auth expectations, data sensitivity, multi-tenancy. Infer what you can from the repo and mark it as assumed.
2. **Discover the repo.** Languages and frameworks; how it runs (server, CLI, library, worker); entrypoints. Search for routes and handlers, message consumers, authn/session/token code, authorization checks, parsers and deserializers, template rendering, file upload/read and archive extraction, DB/queue/cache clients and query construction, secrets and config loading, outbound HTTP clients and webhooks, subprocess and sandboxing, logging and error paths, and CI/release pipelines. Use `rg -nH` (it skips binaries by default) or `grep -rnHI` so every hit carries its path and line.
3. **System model.** Primary components, data stores and integrations. For each trust boundary record source and destination, data crossing it, channel/protocol, and guarantees (auth, mTLS, origin checks, schema validation, rate limits).
4. **Assets and attacker model.** Assets that drive risk (credentials, PII, integrity-critical state, availability-critical components, build artifacts, model weights, audit logs) with the C/I/A objective. Attacker capabilities realistic for the exposure, and non-capabilities that prevent inflated severity.
5. **Abuse paths.** Write threats as multi-step attacker stories tied to entry points, boundaries and privileged components: goal, steps, impact. Keep the set small and specific.
6. **Prioritize.** Likelihood and impact as low/medium/high with one or two sentences each; priority critical/high/medium/low from likelihood x impact, adjusted for existing controls. Name the assumptions that most move the ranking.
7. **Check in before the final report.** List 3 to 6 key assumptions and ask 1 to 3 targeted questions (owner and environment, users and scale, deployment, authn/authz, exposure, data sensitivity, tenancy). Wait for the answer. If the user cannot answer, proceed and mark conclusions conditional.
8. **Mitigations.** For each high or critical threat: existing controls with evidence, gaps, concrete recommendations tied to a component or boundary ("enforce schema at the upload gateway before the parser"), and detection ideas.
9. **Quality check.** Every discovered entry point covered; every boundary appears in at least one threat; runtime vs CI/dev separated; user answers reflected; assumptions and open questions explicit.

## LLM and agent systems

When the system calls a model, add the model and each content source as components, and add boundaries where untrusted text enters a prompt and where model output reaches a tool, renderer, store or URL. Model these abuse paths (detail and controls in `llm-app-security`):

- Indirect prompt injection through retrieved documents, tool output, web pages, email or memory, steering a tool call or answer.
- Cross-tenant retrieval when ACL filters are applied in the prompt or by caller-supplied values instead of the data layer.
- Exfiltration through rendered images and links, fetch tools, tool arguments or DNS.
- Excessive agency: broad tool credentials, missing per-action authorization, or approvals not bound to the exact action.
- RAG and memory poisoning by whoever can write indexed content, including the agent's own outputs.
- Model output reaching SQL, shell, `eval`, templates or file paths.
- Unbounded consumption: token, loop and cost exhaustion.

Treat prompt instructions and filters as non-controls when assessing existing mitigations, because prompt injection has no reliable in-model fix.

## On-prem and air-gapped deployments

The NSA/CISA joint guidance *Deploying AI Systems Securely* (2024) covers on-premises AI. Use it with these model adjustments:

- **Attacker model shifts inward.** Weight insiders, compromised internal hosts and operators. Treat "internal network only" as an assumption to check against network policy, not a control. Model unauthenticated internal services: model servers, vector DBs, admin UIs, metrics endpoints.
- **The import path is the supply chain.** Updates, packages, container images and model weights arrive by transfer media or a one-way gateway. Model tampering at that boundary. The guidance recommends verifying artifacts with signatures and checksums, inspecting imported models in a separate zone before deployment, and keeping hashes in a vault or HSM. Ask who signs, where the hashes come from and what is checked on the inside.
- **Patch latency is a likelihood factor.** Offline mirrors lag advisories, so known-vulnerable dependencies stay exploitable longer; record mirror age as an assumption.
- **Model weights are an asset.** The guidance recommends restricted access with two-person control, encryption at rest with keys in an HSM, and isolated weight storage.
- **Detection without SaaS.** Logs, alerting and time sync stay inside. Check that they exist, that audit logs are tamper-resistant, and that clock drift cannot break token expiry checks.
- **Different SSRF targets.** Cloud metadata endpoints may be absent, but internal admin APIs, cluster APIs and data stores are reachable from application hosts.
- **Internal PKI.** Check how the internal CA is protected and whether services verify certificates or disable verification for convenience.

## Report format

Present the check-in first. The final Markdown uses these sections in order:

1. Executive summary: one paragraph on top risk themes.
2. Scope and assumptions: in-scope and out-of-scope paths, assumptions, open questions that would change ranking.
3. System model: components; data flows and trust boundaries as arrow bullets (`Internet -> API`) with data, channel, guarantees and validation; one Mermaid diagram.
4. Assets and security objectives: table `Asset | Why it matters | C/I/A`.
5. Attacker model: capabilities and non-capabilities.
6. Entry points and attack surfaces: table `Surface | How reached | Trust boundary | Notes | Evidence`.
7. Top abuse paths: up to 10 numbered sequences, usually 5 or more; list fewer when the evidence supports fewer, and say so.
8. Threat model table: `Threat ID | Threat source | Prerequisites | Threat action | Impact | Impacted assets | Existing controls (evidence) | Gaps | Recommended mitigations | Detection ideas | Likelihood | Impact severity | Priority`. IDs `TM-001`, `TM-002` and so on; priority one of critical, high, medium, low.
9. Criticality calibration: what each level means for this repo, 2 to 3 examples each.
10. Focus paths for manual review: up to 30 repo paths with reason and threat IDs; a narrow target may have only one.
11. Quality check results.

Mermaid rules that keep the diagram rendering: `flowchart TD` or `LR`; only `-->` arrows; simple IDs with quoted labels (`A["API"]`); subgraphs for trust zones; no `title` or `style`; edge labels plain words only; no paths or URLs in labels.

```mermaid
flowchart LR
  subgraph Internet
    U["User"]
  end
  subgraph App_zone
    API["API"]
    LLM["Model server"]
    VDB["Vector DB"]
  end
  U -->|HTTPS| API
  API -->|query| VDB
  API -->|prompt| LLM
```

## Calibration defaults

- High: pre-auth RCE, auth bypass, cross-tenant access, sensitive data exfiltration, key or token theft, model or config integrity compromise, sandbox escape.
- Medium: targeted DoS of critical components, partial data exposure, rate-limit bypass with measurable impact, log poisoning that affects detection.
- Low: low-sensitivity leaks, noisy DoS with easy mitigation, issues needing unlikely preconditions.

## Pitfalls

- Generic checklists in place of repo-specific abuse paths.
- Counting a control as present because a README mentions it; anchor it in code or config, or list it as unverified.
- Severity inflated by ignoring non-capabilities, or deflated by trusting "internal only".
- Skipping the check-in and presenting assumed context as fact.

## Sources

- https://github.com/openai/skills/tree/main/skills/.curated/security-threat-model (SKILL.md, references/prompt-template.md, references/security-controls-and-assets.md)
- https://github.com/trailofbits/skills-curated/tree/main/plugins/openai-security-threat-model (vetted copy; content matches upstream apart from frontmatter)
- https://www.ic3.gov/CSA/2024/240415.pdf (NSA AISC et al., Deploying AI Systems Securely, April 2024)
- https://genai.owasp.org/llm-top-10/ and https://genai.owasp.org/resource/owasp-top-10-for-agentic-applications-for-2026/ (threat categories for LLM and agent systems)

## Attribution

The workflow, grounding rules, report format, Mermaid rules and calibration defaults are adapted from OpenAI's `security-threat-model` skill (https://github.com/openai/skills/tree/main/skills/.curated/security-threat-model), licensed under the Apache License 2.0 (https://www.apache.org/licenses/LICENSE-2.0). Changes: condensed into one file, made report-only, and extended with LLM/agent and on-prem/air-gapped sections. The Trail of Bits curated copy (https://github.com/trailofbits/skills-curated) was used for cross-checking.
