---
name: auth-oidc
description: "Designs and reviews OAuth 2.0/OIDC login, PKCE and BFF choices, JWT/JWKS validation, sessions and CSRF, refresh tokens, password hashing, MFA, API keys, service-to-service auth and per-object/tenant authorisation in FastAPI services and React SPAs. Designs login, tokens and sessions; reviews of authorisation across a service defer to appsec-web."
disable-model-invocation: true
---

# Design and review authentication and authorisation

## When to use

Use when adding or changing login, an OIDC/OAuth integration, token validation, sessions or cookies, API keys, service credentials, or role/tenant/object checks, or when reviewing that code. Review is read-only: report findings with file:line evidence, the reachable precondition and the effect; change code when the user asks.

Not for building an authorization server (use a maintained IdP), a broad web review (`appsec-web`) or credential storage (`secrets-management`).

## Procedure

1. Map principals, issuers, the OAuth client, the resource servers and where each token or session lives, including other routes to the same data (exports, WebSockets, jobs, signed URLs).
2. Choose the flow below and record the reason next to the config.
3. Apply the token checklist at every resource server and the cookie rules wherever a cookie authenticates.
4. Enforce authorisation server-side on every request: function, object, field and tenant (ASVS 8.2, 8.4.1).
5. Check passwords, MFA, API keys and service credentials, add auth logging, then run the Verify tests.

## Flow decisions

- **Browser apps: prefer a backend-for-frontend (BFF).** RFC 10017 (BCP 212) strongly recommends it for business and sensitive apps: the BFF is a confidential client, keeps tokens server-side and gives the browser only a session cookie.
- **Browser-only client** (no backend possible): authorization code + PKCE `S256`, tokens in memory, refresh tokens rotated or DPoP-bound, nothing in `localStorage`/`sessionStorage` (OWASP Session Management). No storage choice stops XSS from taking tokens or starting a fresh flow (RFC 10017 §8); CSP and output encoding are the XSS defence.
- **Excluded:** implicit grant (RFC 9700 SHOULD NOT; ASVS 10.4.4 must not) and password grant (RFC 9700 MUST NOT).
- **PKCE for every client**, confidential included (ASVS 10.4.6: `code_challenge` required, `plain` rejected). Keep `state` bound to the session as well; PKCE replaces it for CSRF only once you have confirmed the IdP enforces PKCE (RFC 9700 §2.1). With OIDC, check the ID token `nonce` (ASVS 10.5.1) and that `aud` (a string or an array) contains `client_id` and no audience the client does not trust (OIDC Core §3.1.3.7). Requiring a present `azp` to equal `client_id` is client policy: Core defers `azp` validation to the extension that issues it.
- **Redirects and mix-up:** exact-match redirect URIs; allow-list any post-login `next=` (RFC 9700 §4.11); with several IdPs, abort when the response `iss` (RFC 9207) differs from the issuer you started with.
- **Service-to-service:** client credentials with `private_key_jwt` or mTLS rather than shared secrets (RFC 9700 §2.5), one audience per downstream API, short-lived tokens. Acting for a user, authorise on that user's permissions, not the service's (ASVS 8.3.3).
- **API keys:** 128+ random bits, a recognisable prefix (helps secret scanners), sent in a header not a URL (OWASP REST), stored hashed (a fast hash suffices for 112+ bit random secrets, by analogy to ASVS 6.5.2), scoped, expiring, revocable. Not the sole control for high-value resources, and not a session token (ASVS 7.2.2).

## Token validation checklist (resource server)

- Algorithms come from configuration, never the token header; never accept both HMAC and RSA/EC for one issuer (key confusion); reject `none`. HMAC secrets are random and at least the hash size (256 bits for HS256).
- Keys come only from the configured issuer's JWKS; ignore `jku`, `x5u` and embedded `jwk` headers (RFC 8725 §3.10, ASVS 9.1.3).
- `iss` matches exactly; `aud` contains this API's identifier (ID tokens and tokens for sibling APIs fail here); `exp` is required; `nbf` is honoured; leeway is seconds, not minutes.
- If the IdP issues RFC 9068 tokens, require `typ` `at+jwt` or `application/at+jwt`, compared case-insensitively (§4; its own example uses `at+JWT`; RFC 7515 §4.1.9), and that profile's required claims: `client_id`, `iat` and `jti` besides `iss`, `exp`, `aud` and `sub` (§2.2); test each omission separately. Distinct token kinds from one issuer need mutually exclusive rules (RFC 8725 §3.12).
- Identify users by `iss` + `sub`, never by email (ASVS 10.3.3). Check `scope`/roles after validation and `acr`/`amr`/`auth_time` where step-up matters.
- Self-contained tokens stay valid until `exp`: keep access tokens to minutes, and add a `jti`/per-user cutoff denylist only where logout or disablement must take effect immediately (ASVS 7.4.1).
- JWKS: cache with a TTL, refetch once on an unknown `kid` with a cooldown, use a timeout, and answer 503, not 401, when keys cannot be fetched. Air-gapped: point at the on-prem IdP's JWKS.

## FastAPI notes

Authenticate in a dependency, not only middleware: middleware lacks route and object context. Attach it with `include_router(protected, dependencies=[Depends(principal)])` and keep public routes on a separate router; handlers needing the principal declare it too (router dependencies pass no value; FastAPI runs a shared dependency once per request). The JWKS fetch blocks, so use a sync `def` dependency (run in the threadpool).

```python
bearer = HTTPBearer(auto_error=False)
jwks = jwt.PyJWKClient(settings.jwks_url, lifespan=300, timeout=5)

def principal(creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> Principal:
    denied = HTTPException(401, headers={"WWW-Authenticate": "Bearer"})
    if creds is None:
        raise denied
    try:
        key = jwks.get_signing_key_from_jwt(creds.credentials)
        tok = jwt.decode_complete(
            creds.credentials, key, algorithms=["RS256"],
            audience=settings.api_audience, issuer=settings.issuer, leeway=30,
            options={"require": ["exp", "iss", "aud", "sub"]
                     + (["client_id", "iat", "jti"] if settings.require_at_jwt else [])},
        )
    except jwt.PyJWKClientConnectionError:
        raise HTTPException(503) from None
    except jwt.PyJWTError:
        raise denied from None
    typ = str(tok["header"].get("typ", "")).lower()  # media types are case-insensitive
    if settings.require_at_jwt and typ not in ("at+jwt", "application/at+jwt"):
        raise denied
    c = tok["payload"]
    return Principal(c["iss"], c["sub"], c.get("tenant"), frozenset(c.get("scope", "").split()))
```

PyJWT checks `exp` only when present, hence `require`. Missing scope is 403 `insufficient_scope` (RFC 6750 §3.1); the FastAPI scopes tutorial returns 401. Scope the object query by tenant and answer as for a missing object when existence is itself sensitive:

```python
doc = await repo.get(doc_id, tenant_id=p.tenant)
if doc is None or not policy.can_read(p, doc):
    raise HTTPException(404)
```

## Sessions, cookies and CSRF

- Session IDs: CSPRNG, 128+ bits (ASVS 7.2.3); new ID at login and privilege change (fixation); server-side invalidation at logout and disablement; documented idle and absolute timeouts enforced server-side (OWASP: 15–30 min idle low risk, 2–5 min high value, 4–8 h absolute).
- Cookie: `__Host-` prefix, `Secure`, `HttpOnly`, `Path=/`, no `Domain`, `SameSite=Strict` (RFC 10017 for BFFs). The short-lived login-transaction cookie holding `state`, `nonce` and the PKCE verifier must survive the return from an IdP on another site, which drops Strict cookies. `SameSite=Lax` works for the default query-mode redirect (a top-level GET). `response_mode=form_post` returns by cross-site POST, which drops Lax cookies too, so that mode needs `SameSite=None; Secure` on this cookie only; keep it short-lived, single-use and checked against `state`.
- SameSite is defence in depth: cookie-authenticated state changes also need a custom request header (forces a CORS preflight, RFC 10017) or a CSRF token, a strict CORS origin allow-list, and no state change on GET.
- Refresh tokens: rotation that revokes the whole family on reuse, or sender-constraining (RFC 9700 §4.14, ASVS 10.4.5), plus an absolute lifetime (10.4.8). In a BFF they stay server-side, encrypted at rest.

## Passwords and MFA (only when you own password login)

- argon2id, OWASP minimum m=19456 KiB, t=2, p=1 (or a listed equivalent). `argon2-cffi` `PasswordHasher()` defaults (RFC 9106 low-memory: 64 MiB, t=3, p=4) exceed it; lower only when memory-bound, and call `check_needs_rehash` after login to upgrade old hashes. bcrypt is legacy: 72-byte input limit, cost 10+.
- Length 15+ without MFA or 8+ with MFA, maximum at least 64, no composition rules, breached and common password blocking, no forced periodic rotation (OWASP Authentication, ASVS 6.2).
- Same error, status and timing for unknown user, wrong password and locked account; per-account failure counters that attackers cannot use to lock users out.
- MFA for admin and sensitive roles, prefer passkeys; reset must not bypass MFA (ASVS 6.4.3); OTP and recovery codes single-use. Re-authenticate before email, MFA or recovery changes (ASVS 7.5.1), via OIDC `max_age`/`auth_time` with an IdP.

## Logging

Log login success/failure, token validation failures, authorisation denials, lockouts, MFA, credential and privilege changes and break-glass use, with `iss`+`sub`, client ID, request ID and a reason code. Never log passwords, tokens, authorization codes, `Authorization` headers or raw session IDs (hash for correlation) (OWASP Logging).

## Pitfalls

- Decoding with `verify_signature: False` to "peek", then trusting the claims.
- Role checks only in React; list, search and export endpoints that skip the tenant filter.
- Tokens in query strings or logs (RFC 6750 §2.3, RFC 9700 §4.3.2).
- CORS reflecting arbitrary `Origin` with credentials.

## Verify

Test: no token, expired, wrong `aud`/`iss`, `alg: none`, HS256 signed with the RSA public key, unknown `kid`, tampered payload (401); missing scope (403); another user's or tenant's object (404/403); session reuse after logout; a test walking `app.routes` that fails when a non-allow-listed route lacks the auth dependency. Check cookie flags and the login redirect in a real browser. Report which cases ran and which were only reasoned about.

## Sources

- https://www.rfc-editor.org/rfc/rfc9700.html
- https://www.rfc-editor.org/rfc/rfc8725.html
- https://www.rfc-editor.org/rfc/rfc9068.html
- https://openid.net/specs/openid-connect-core-1_0.html (§3.1.3.7)
- https://openid.net/specs/oauth-v2-form-post-response-mode-1_0.html
- https://www.rfc-editor.org/rfc/rfc6750.html
- https://www.rfc-editor.org/info/rfc10017 (read as draft-ietf-oauth-browser-based-apps-27)
- https://raw.githubusercontent.com/OWASP/ASVS/master/5.0/en/0x15-V6-Authentication.md
- https://raw.githubusercontent.com/OWASP/ASVS/master/5.0/en/0x16-V7-Session-Management.md
- https://raw.githubusercontent.com/OWASP/ASVS/master/5.0/en/0x17-V8-Authorization.md
- https://raw.githubusercontent.com/OWASP/ASVS/master/5.0/en/0x18-V9-Self-contained-Tokens.md
- https://raw.githubusercontent.com/OWASP/ASVS/master/5.0/en/0x19-V10-OAuth-and-OIDC.md
- https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html
- https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html
- https://cheatsheetseries.owasp.org/cheatsheets/Authorization_Cheat_Sheet.html
- https://cheatsheetseries.owasp.org/cheatsheets/JSON_Web_Token_Cheat_Sheet.html
- https://cheatsheetseries.owasp.org/cheatsheets/OAuth2_Cheat_Sheet.html
- https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html
- https://cheatsheetseries.owasp.org/cheatsheets/REST_Security_Cheat_Sheet.html
- https://cheatsheetseries.owasp.org/cheatsheets/Logging_Cheat_Sheet.html
- https://pyjwt.readthedocs.io/en/stable/api.html
- https://argon2-cffi.readthedocs.io/en/stable/api.html
- https://fastapi.tiangolo.com/tutorial/bigger-applications/
- https://fastapi.tiangolo.com/advanced/security/oauth2-scopes/
- https://fastapi.tiangolo.com/tutorial/dependencies/sub-dependencies/
