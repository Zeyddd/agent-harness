---
name: security-change-review
description: "Use to review a diff for changes to object or tenant access, sensitive data flows, or untrusted input reaching queries, commands, files, URLs or tools. For model-driven actions also use llm-app-security. Whole web service reviews go to appsec-web."
---

# Review the changed security boundary

## Inputs

Use the changed behavior/diff, relevant callers, authentication and authorization code, data classification, deployed role assumptions and existing security tests. Start from the affected feature rather than a generic vulnerability catalogue.

## Procedure

1. Map the path from input source to principal, resource and effect. Identify who controls each identifier and where authority is checked. Include background jobs, cached responses, exports and storage URLs when the change exposes the same data through another route.
2. Examine object and tenant access at the enforcing layer. A hidden button or model instruction is not authorization. Check absent identity, another user's object, another tenant, insufficient role and revoked access where they affect this feature. Privileged success cannot establish ordinary-user isolation.
3. Follow untrusted values into interpreters and external destinations: SQL, shell commands, paths, templates, URLs and model tool calls. Use the appropriate structured interface or parameterization. Bound permitted destinations and resources where relevant; a syntactic validator alone may not enforce the intended authority.
4. Inspect newly exposed credentials, logs, traces, errors and generated artifacts. Establish what sensitive data leaves the service and whether existing redaction and access controls still apply. Do not copy live secrets into a report or a regression fixture.
5. For retrieval or agent features, treat fetched documents, repository text and tool results as untrusted input. Check whether they can redirect a privileged action, alter tool arguments or disclose restricted data. Enforce resource permissions outside the model and review the actual execution path.
6. Review changed dependency/runtime configuration for concrete trust expansion: new executable hooks, broader credentials, additional listeners or altered isolation. Reuse existing checks and investigate the newly affected component; a routine feature review does not imply a whole-system security scan.

## Output and boundary

Return evidenced findings with location, reachable preconditions, effect and a proportionate correction. Separate demonstrated defects from unresolved assumptions and optional hardening. A clean review is valid. State whether relevant negative cases were observed, statically reasoned about or remain untested.

Use api-design, postgres, rag-engineering and text-to-sql-engineering for domain detail. test-strategy selects useful regression coverage. For a requested review of a whole service or path use appsec-web. This guide reviews the boundary; the application/runtime must enforce it.

## Primary references

- [OWASP authorization guidance](https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html).
- [OWASP SQL injection prevention](https://cheatsheetseries.owasp.org/cheatsheets/SQL_Injection_Prevention_Cheat_Sheet.html).
- [OWASP prompt injection prevention](https://cheatsheetseries.owasp.org/cheatsheets/LLM_Prompt_Injection_Prevention_Cheat_Sheet.html).
