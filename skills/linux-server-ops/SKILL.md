---
name: linux-server-ops
description: "Operates services on Linux hosts: hardened systemd units for Python/Node apps, journalctl debugging, nginx or Caddy reverse proxy for FastAPI/uvicorn, TLS settings and renewal, firewall and log rotation, with config validation before every reload. Proposes changes; does not apply them unasked."
disable-model-invocation: true
---

# Operating services on Linux servers

## When to use

Writing or reviewing a systemd unit, debugging a failing service, configuring nginx or Caddy in front of an app, TLS setup or renewal, firewall rules, journal or log disk use. Not for Kubernetes workloads.

## Boundary

System configuration is shared state. Read freely within the rules below, but present changes as a diff plus the exact commands, and run them only after the user approves. Include the rollback: restore only the files you changed from the copies you kept. `systemctl revert app` is not that rollback: it deletes every drop-in and `/etc` override of the unit, including ones that predate your change.

`nginx -T`, `systemctl cat`, `systemctl status` (its process tree shows `ExecStart` arguments) and raw reads of config can print credentials. Never print values of `ExecStart*`, `Environment*`, `proxy_set_header`, `add_header`, `auth_basic_user_file`, `ssl_*key*` or any header or credential directive; report the directive name, file, line and whether it is set. Print values only via the allowlists below (whole lines holding one plain, non-secret directive):

```sh
c=/etc/nginx/sites-available/app
grep -HnowE 'server|location|proxy_pass|proxy_set_header|add_header|auth_basic_user_file|ssl_certificate|ssl_certificate_key|ssl_password_file' "$c"
grep -HnE '^[[:space:]]*(server_name|listen|root|include|ssl_certificate)[[:space:]]+[][A-Za-z0-9 ._:/*-]+;[[:space:]]*$' "$c"
grep -HnE '^[[:space:]]*proxy_pass[[:space:]]+https?://[A-Za-z0-9.:-]+/?;[[:space:]]*$' "$c"
grep -HnoE '^[A-Za-z]+=' <unit or drop-in>
systemctl show app -p User,Group,Restart,ProtectSystem,ReadWritePaths
```

For a Caddyfile, list names the same way (`reverse_proxy|header_up|header|basic_auth|tls`).

## Safe change procedure

1. Capture current state: `systemctl show -p FragmentPath -p DropInPaths app.service` gives the real unit file and existing drop-ins; project their directives as above. Likewise for the server block or Caddyfile; run `ufw status verbose`. Before editing, back up each file's resolved contents to a fresh directory outside loaded config directories, recording links separately (`cp -a` of a `sites-enabled` symlink copies only the link): `b=$(sudo mktemp -d /var/backups/change.XXXXXX)`, then per file `sudo cp -p --parents -- "$(readlink -f -- "$f")" "$b"` and `ls -l -- "$f" | sudo tee -a "$b/LINKS" >/dev/null`.
2. Change a packaged unit through a drop-in: `systemctl edit app` writes `/etc/systemd/system/app.service.d/override.conf` and reloads systemd. To roll back, remove or restore that one file and `daemon-reload`.
3. Validate before applying. Messages can quote values: report each validator's exit status (`>/dev/null 2>&1; echo $?`) and, on failure, only the locations it names (`2>&1 | grep -oE '/[^ :"]+:[0-9]+'`):
   - `systemd-analyze verify <FragmentPath from step 1>`; after `daemon-reload` and before restarting, `systemctl show app -p <changed non-secret properties>` confirms the merged unit carries your values
   - `nginx -t` (syntax plus opening referenced files)
   - `caddy validate --config /etc/caddy/Caddyfile` (loads and provisions modules without running)
4. Apply: `systemctl daemon-reload` (after editing files directly) then `systemctl restart app`; `nginx -s reload` or the distro's `systemctl reload nginx` (a bad config leaves the old one running); `caddy reload --config /etc/caddy/Caddyfile`.
5. Confirm: `systemctl show app -p ActiveState,Result,ExecMainStatus,NRestarts` (exit code, restarts), `journalctl -u app -b -n 50`, an HTTP request through the proxy.

## Hardened unit for a Python (uvicorn) service

```ini
[Unit]
Description=Example API
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
Type=exec
User=app
Group=app
WorkingDirectory=/opt/app
EnvironmentFile=/etc/app/app.env
LoadCredential=db_password:/etc/app/secrets/db_password
ExecStart=/opt/app/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --timeout-graceful-shutdown 20
Restart=on-failure
RestartSec=2s
RestartSteps=5
RestartMaxDelaySec=60s
TimeoutStopSec=30s
StateDirectory=app
LogsDirectory=app
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictNamespaces=yes
RestrictRealtime=yes
RestrictSUIDSGID=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
SystemCallArchitectures=native
SystemCallFilter=@system-service
CapabilityBoundingSet=
MemoryHigh=1G
MemoryMax=1500M
TasksMax=512
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
```

Decision rules:
- `Type=exec` is systemd's recommendation for long-running services (start fails visibly if the binary cannot run); use `notify` only when the app sends readiness.
- `Restart=on-failure` is the recommended policy. Restarts count against `StartLimitIntervalSec`/`StartLimitBurst`; after that the unit stays failed until `systemctl reset-failed app`. `RestartSteps` + `RestartMaxDelaySec` add exponential backoff.
- `ProtectSystem=strict` makes everything read-only; grant writes only through `StateDirectory=` (`/var/lib/app`, `$STATE_DIRECTORY`), `LogsDirectory=`, `CacheDirectory=` or `ReadWritePaths=`.
- Secrets: systemd.exec deems environment variables unsuitable. Use `LoadCredential=` and read `$CREDENTIALS_DIRECTORY/db_password`. `EnvironmentFile=` is for non-secret config; a `-` prefix makes it optional; `$` is not expanded in `Environment=`.
- `MemoryDenyWriteExecute=` breaks code generated at runtime: drop it for Node.js (V8 JIT) and Python stacks that JIT-compile.
- `MemoryHigh=` throttles; `MemoryMax=` triggers the OOM killer inside the unit. `CPUQuota=` and `TasksMax=` are hard caps.
- A `LimitNOFILE` soft limit above 1024 breaks programs that use `select()`.
- Bind the app to 127.0.0.1 or a Unix socket and let the proxy own ports 80/443, so the app needs no capabilities.
- `systemd-analyze security app.service` scores systemd sandboxing only (0-10 exposure): a guide to unused hardening, not proof of safety. Test the app after each step: a denied system call kills it with `SIGSYS` by default; filesystem restrictions show as permission or read-only errors in the journal.

## Debugging with journalctl

- `journalctl -u app -b` this boot; `-b -1` the previous one (`--list-boots`).
- `-p warning` (that level and more severe), `--since`/`--until`, `-f` follow, `-n 200`, `-g 'Traceback|ERROR'` (lowercase pattern is case-insensitive), `-o short-iso`/`json`, `--no-pager` when captured.
- `-k` shows kernel messages (OOM kills); `-x` adds catalog text, omit it in bug reports.

## Reverse proxy for FastAPI/uvicorn

uvicorn trusts `X-Forwarded-*` only from `--forwarded-allow-ips` (default `127.0.0.1,::1`). Same-host proxy: defaults work. Proxy on another host: list its address, not `*`, unless only the proxy can reach the app. If the proxy strips a path prefix, run with `--root-path /prefix`.

**nginx**
```nginx
map $http_upgrade $connection_upgrade { default upgrade; '' close; }

server {
    listen 443 ssl;
    server_name api.example.org;
    client_max_body_size 25m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 300s;
    }
}
```
- `proxy_set_header` in a block discards every inherited one; repeat the full set wherever any is set.
- `proxy_http_version` defaults to 1.1 only from nginx 1.29.7; set it for WebSockets and keepalive on older builds.
- `client_max_body_size` defaults to 1m (413 above it); size it for uploads.
- `proxy_read_timeout` (60s) is between two reads, not the whole response; raise it for slow first bytes or idle WebSockets.
- Streaming (SSE, token streams): `proxy_buffering off` in that location, or the app sends `X-Accel-Buffering: no`.
- `proxy_pass` with a URI part (`http://up/v1/`) replaces the matched prefix; without one the URI passes unchanged.

**Caddy**
```caddyfile
api.example.org {
    request_body {
        max_size 25MB
    }
    reverse_proxy 127.0.0.1:8000
}
```
Caddy passes `Host` through, sets `X-Forwarded-For/Proto/Host`, upgrades WebSockets, and flushes `text/event-stream` immediately (`flush_interval -1` for other streams). Set `trusted_proxies` globally when Caddy sits behind a load balancer.

## TLS and renewal

- Profile: TLSRef (successor to Mozilla Server Side TLS) "Intermediate" for general servers: TLS 1.2 and 1.3; TLS 1.2 ciphers ECDHE-ECDSA/RSA with AES128-GCM-SHA256, AES256-GCM-SHA384, CHACHA20-POLY1305; ECDSA P-256 certificate preferred (RSA 2048 acceptable); ffdhe2048 DH; HSTS `max-age=63072000` once HTTPS is stable. Generate server-specific config at configurator.tlsref.org (needs network; supply server and OpenSSL versions).
- Caddy: automatic HTTPS for public names needs DNS pointing at the host, ports 80/443 reachable and a persistent writable data directory; defaults are TLS 1.2-1.3. Internal or offline hosts: `tls internal` or `tls /path/cert.pem /path/key.pem`.
- Certbot: renewal is usually preinstalled (`systemctl list-timers`); test with `certbot renew --dry-run`; reload nginx from `--deploy-hook`; point nginx at `/etc/letsencrypt/live/<name>/fullchain.pem` and `privkey.pem` instead of copying them.

## Firewall (ufw)

```sh
ufw allow 22/tcp
ufw default deny incoming
ufw default allow outgoing
ufw allow 80/tcp
ufw allow 443/tcp
ufw --dry-run enable
```
Allow SSH before `ufw enable` (enabling can drop the session). `ufw limit ssh/tcp` rate-limits (6 connections in 30 s). Docker-published ports bypass ufw (Docker routes in the `nat` table) and bind all host addresses by default; publish as `-p 127.0.0.1:8000:8000` behind the proxy.

## Disk and logs

- `journalctl --disk-usage`; cap with `SystemMaxUse=` in `/etc/systemd/journald.conf.d/size.conf`. `--vacuum-size=`/`--vacuum-time=` remove only archived files (add `--rotate` first).
- Files under `LogsDirectory`: a logrotate stanza with `daily`, `rotate 14`, `compress`, `delaycompress`, `missingok`, `notifempty`; prefer a `postrotate` reopen signal over `copytruncate`, which can lose lines. Test with `logrotate -d /etc/logrotate.conf`.

## Pitfalls and verification

- `After=` orders but does not pull a unit in; `Requires=`/`Wants=` pull in but do not order. Use both for a dependency.
- After any change: `systemctl is-active app` passes, `journalctl -u app -p warning -b` is clean, `systemd-analyze security app.service` did not regress, and a request through the proxy returns the expected status, scheme in redirects and client IP in app logs.

## Sources

- https://www.freedesktop.org/software/systemd/man/latest/ : org.freedesktop.systemd1, systemd.service, systemd.exec, systemd.unit, systemd.resource-control, systemd-analyze, systemctl, journalctl, journald.conf (each `.html`)
- https://nginx.org/en/docs/ : http/ngx_http_proxy_module, http/ngx_http_core_module, http/websocket, switches, beginners_guide (each `.html`)
- https://caddyserver.com/docs/ : caddyfile/directives/ (reverse_proxy, tls, request_body), automatic-https, command-line
- https://github.com/encode/uvicorn (`docs/settings.md`)
- https://fastapi.tiangolo.com/advanced/behind-a-proxy/
- https://wiki.mozilla.org/Security/Server_Side_TLS (moved notice), https://docs.tlsref.org/server-side-tls.html, https://configurator.tlsref.org/
- https://eff-certbot.readthedocs.io/en/stable/using.html
- https://manpages.ubuntu.com/manpages/noble/en/man8/ufw.8.html
- https://docs.docker.com/engine/network/ : packet-filtering-firewalls/, port-publishing/
- https://www.gnu.org/software/coreutils/manual/html_node/cp-invocation.html
- https://man7.org/linux/man-pages/man8/logrotate.8.html
