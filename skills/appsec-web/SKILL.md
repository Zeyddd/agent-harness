---
name: appsec-web
description: "Security review of Python FastAPI backends and React/TypeScript frontends: authorization, CORS, CSRF, JWT, mass assignment, uploads, SSRF, XSS, token storage and deployment config, mapped to OWASP API Top 10 2023. Use when asked for a web/API security review or report. Report-only. Also carries a repo-wide, confidence-filtered vulnerability pass (references/security-repo-review/). A single changed boundary is security-change-review; whole-system threats are threat-model; model-reads-untrusted-text risks are llm-app-security; login and token design is auth-oidc."
disable-model-invocation: true
---

# Review a FastAPI + React application for security

## When to use

Use when the user asks for a security review, audit or best-practices report of a FastAPI service, a React/TypeScript UI, or both. For LLM/RAG features add `llm-app-security`; for a whole-system model use `threat-model`. Report-only: read code and config, report findings, change or commit nothing. Offer fixes afterwards, one at a time, on request.

## Procedure

1. Identify every framework and the deployment context: entrypoints, Dockerfiles, Helm/Compose, proxy config, env flags. Record controls not visible in the repo (proxy, WAF, TLS terminator) as "verify at the edge", neither defect nor pass.
2. Work through the checks below, backend first. WebSockets need the same authentication plus an `Origin` allow-list check in the handshake handler: Starlette's `CORSMiddleware` skips WebSocket scopes.
3. Trace each candidate from source (attacker-controlled or not) to sink and find the protecting control before reporting. Read installed versions from the lockfile.

## FastAPI checks

- **Object-level authorization (API1).** Every handler that loads a resource by a caller-supplied ID checks ownership/tenant/ACL for that object, ideally in the query (`WHERE id = :id AND tenant_id = :tenant`). Random UUIDs reduce guessing but are not authorization (OWASP Authorization Cheat Sheet).
- **Function-level authorization (API5).** Auth lives in router-level `dependencies=[Depends(...)]` so a new route cannot forget it; public routes are explicit. Flag `if user is None` checks scattered inside handlers.
- **Property-level authorization (API3).** Input: write endpoints take dedicated Pydantic models without privileged fields (`role`, `is_admin`, `tenant_id`, `owner_id`); no `await request.json()` passed into ORM constructors or `update(**payload)`. Pydantic ignores unknown fields by default, so the risk is input models that declare privileged fields; `model_config = ConfigDict(extra="forbid")` turns silent drops into errors. Output: `response_model` (or a return annotation) filters output to the declared fields, so check that public models exclude hashes, internal flags and other tenants' data, and that no route returns ORM objects or dicts without one. A directly returned `Response`/`JSONResponse` skips that filtering; check each return branch.
- **CORS.** `allow_origins=["*"]` with `allow_credentials=True` works despite FastAPI's docs: Starlette's `CORSMiddleware` echoes the request's `Origin` with `Access-Control-Allow-Credentials: true` (preflights always; simple responses only to requests with a `Cookie` through 0.52.x, any `Origin` from 1.0). For data authorized by ambient credentials (cookies, HTTP auth), another site reads a response only if that pair is returned, its request opts in (`credentials: "include"`, `withCredentials`) and the browser sends them; critical when `SameSite=None` cookies reach sensitive responses. Without credentials, `Access-Control-Allow-Origin: *` still exposes anything authorized by network position (intranet, IP allowlist). Also flag broad `allow_origin_regex` (unescaped dots, any subdomain) and reflected origins. CORS controls browsers only; it is not API authorization.
- **Trusted hosts.** Without `TrustedHostMiddleware` (`fastapi.middleware.trustedhost`, default `allowed_hosts=["*"]`) or an edge equivalent, flag code that builds reset links or callbacks from `request.url`/`base_url`.
- **Docs exposure.** Production public apps set `openapi_url=None` (which also disables `/docs` and `/redoc`) or protect them at the edge. Severity rises for internal or admin APIs.
- **Debug and dev server.** `FastAPI(debug=True)`, `--reload` or `fastapi dev` in production entrypoints.
- **Proxy trust.** Uvicorn honors proxy headers by default only from `127.0.0.1`/`::1`; flag `--forwarded-allow-ips='*'` (or `FORWARDED_ALLOW_IPS=*`) unless only the real proxy can reach the app, and security decisions on `X-Forwarded-For`, `request.client.host` or scheme from untrusted hops.
- **JWT and sessions.** The detailed algorithm, claim and session rules live in `auth-oidc`; here confirm only that decode allowlists algorithms and validates `iss`/`aud`.
- **Cookies and CSRF.** Detail is in `auth-oidc`; confirm cookie-authenticated, state-changing routes have CSRF protection and `Origin`/`Sec-Fetch-Site` checks.
- **Uploads.** Starlette's `max_part_size` (1 MB) applies only to non-file fields; file parts spool to disk without a cap. Require an edge body limit (nginx `client_max_body_size`, ingress annotation) and an app-side chunked read that aborts past a maximum. Allowlist extensions after decoding, treat `Content-Type` and magic bytes as hints, store under generated names outside any `StaticFiles` mount, serve untrusted types as `Content-Disposition: attachment`, and bound decompressed size for archives (OWASP File Upload Cheat Sheet).
- **SSRF (API7).** Any `httpx`/`requests`/`aiohttp` call whose URL, host or redirect target comes from a user, DB row, webhook config or model output. Prefer a host allowlist. Otherwise resolve the name, reject private, loopback, link-local, metadata (`169.254.169.254`, `fd00:ec2::254`), IPv4-mapped and NAT64 ranges after normalizing, and connect to the validated IP so a second DNS lookup cannot rebind. Disable redirects (`requests` follows them by default; `httpx` does not), set timeouts (none by default in `requests`) and add network egress policy.
- **Injection sinks.** f-string SQL into `execute`/`text()`; `subprocess` with `shell=True` or string commands; `Environment.from_string` or `Template()` on user or DB content (SSTI); `FileResponse` or `open` on user paths; `pickle` on untrusted data.
- **Limits and dependencies (API4, API6).** Pagination caps; rate limits on login, OTP, email/SMS and costly flows. Starlette advisories: StaticFiles traversal fixed 0.27.0, multipart DoS 0.40.0, `FileResponse` Range DoS 0.49.1.
- **TLS and HSTS.** Report missing TLS on any non-local deployment and missing HSTS on HTTPS production origins as normal findings, stating where TLS terminates. Recommend HSTS with a short `max-age` first (OWASP's rollout example uses 86400), `includeSubDomains` only when every subdomain serves HTTPS, and `preload` only with explicit owner consent because removal is slow and lock-out is lasting. Make the `Secure` cookie flag environment-driven so local HTTP development keeps working. On-prem: verify the internal CA and that clients do not disable certificate verification.

## React checks

- **`dangerouslySetInnerHTML`, `innerHTML`, `insertAdjacentHTML`, `document.write`:** report when untrusted HTML can reach them; fix by rendering structured data as JSX or sanitizing with DOMPurify. Regex stripping does not sanitize.
- **Markdown:** `react-markdown` is safe by default; flag `rehype-raw` without `rehype-sanitize` and custom `urlTransform`. Remote images in rendered Markdown are a tracking and exfiltration channel when the content is user- or model-authored.
- **URLs:** values in `href`, `src`, `window.location`, `window.open` or `navigate()` from query strings, storage or API data need a parse-and-allowlist helper (`new URL(value, base)`, scheme `https:` or same-origin relative). React 19 errors on `javascript:` URLs in `src` and `href`; that does not cover `data:` URLs, open redirects or older React versions.
- **Token storage:** access or refresh tokens in `localStorage`/`sessionStorage` are readable by any XSS (OWASP HTML5 Cheat Sheet). Prefer `HttpOnly` cookies with CSRF protection, or short-lived in-memory tokens.
- **Bundle secrets:** `VITE_*`, `REACT_APP_*`, `NEXT_PUBLIC_*` and `public/` config ship to every user.
- **Client-only authorization:** hidden buttons are UX; confirm the API enforces it.
- **Credentialed requests:** `fetch(url, { credentials: "include" })` or `withCredentials` to a destination built from user input; `postMessage` handlers that skip `event.origin` checks.
- **CSP:** required when rendering untrusted content; flag none on the app shell, broad `unsafe-inline`/`unsafe-eval` or `script-src *`. If absent from the repo, mark "verify at edge"; roll out in report-only mode first.

## Pitfalls and upstream corrections

- Upstream said not to report missing TLS or recommend HSTS; this skill reports both in deployment context (OWASP: HSTS stops HTTP downgrade and certificate click-through).
- Upstream's JWT rule cited a FastAPI tutorial; these JWT items cite RFC 8725 and RFC 7519.

## Report format

Executive summary, then sections by severity with numeric IDs. Each finding: ID and API Top 10 mapping; file, symbol and line; evidence snippet; preconditions and impact; minimal fix; interim mitigation; what would make it a false positive. Separate demonstrated defects from "verify at the edge" items and optional hardening. Ask where to write the report file; default `security_best_practices_report.md`.

## Verify

Confirm authorization findings with a concrete second principal (another user, tenant or lower role), traced in code or exercised on a local instance the user runs. State which cases were executed versus statically reasoned about.

## Sources

- https://github.com/openai/skills/tree/main/skills/.curated/security-best-practices (SKILL.md and its FastAPI and React references)
- https://owasp.org/API-Security/editions/2023/en/0x11-t10/
- OWASP Cheat Sheets at https://cheatsheetseries.owasp.org/cheatsheets/: Authorization, Mass_Assignment, Cross-Site_Request_Forgery_Prevention, Server_Side_Request_Forgery_Prevention, Cross_Site_Scripting_Prevention, File_Upload, HTTP_Strict_Transport_Security, HTML5_Security (each `<name>_Cheat_Sheet.html`)
- https://www.rfc-editor.org/rfc/rfc8725 and https://www.rfc-editor.org/rfc/rfc7519 (§4.1.4)
- https://github.com/encode/starlette (`starlette/middleware/cors.py`, `trustedhost.py`, `formparsers.py`, `requests.py`)
- https://github.com/fastapi/fastapi (`docs/en/docs/tutorial/cors.md`, `response-model.md`, `advanced/response-directly.md`, `fastapi/applications.py`)
- https://github.com/jpadilla/pyjwt, https://github.com/pydantic/pydantic (`config.py`), https://github.com/encode/uvicorn (`docs/settings.md`)
- https://www.python-httpx.org/compatibility/
- https://react.dev/blog/2024/04/25/react-19-upgrade-guide, https://github.com/remarkjs/react-markdown

## Attribution

Adapted from OpenAI's `security-best-practices` skill (https://github.com/openai/skills/tree/main/skills/.curated/security-best-practices), licensed under the Apache License 2.0 (https://www.apache.org/licenses/LICENSE-2.0). Changes: narrowed to FastAPI and React, made report-only, TLS/HSTS guidance reversed, JWT and CORS claims corrected. It also adapts the OWASP API Security Top 10 2023 and OWASP Cheat Sheet Series, licensed CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0/), so this skill is distributed under CC BY-SA 4.0, with the Apache-2.0 notice retained for the OpenAI-derived portions.

For a whole-repository, confidence-filtered vulnerability pass (injection, XSS, cryptography, deserialization, file handling, SSRF and more, with per-language and Docker notes), read [security-repo-review](references/security-repo-review/OVERVIEW.md). A single changed boundary is `security-change-review`; login, token and session design is `auth-oidc`.