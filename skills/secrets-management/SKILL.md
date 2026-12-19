---
name: secrets-management
description: "Use to store or inject credentials (.env, secret managers, CI, Compose, Kubernetes), prevent leaks in images, logs, output or prompts, configure gitleaks/TruffleHog scans or respond to suspected leaks. Report only by default. The owner rotates credentials."
---

# Keep secrets out of code, images, logs and agent output

## When to use

Use when a project gains a credential, when setting up or reviewing secret scanning, when deploying secrets to Compose, Kubernetes or CI, when reviewing for hardcoded secrets, or when a leak is suspected.

Default is report-only: scan with redaction and report file, line, commit, rule and the likely owner. Rotation, revocation, `git rm --cached`, history rewrites and commits happen only when the user asks. Propose scanner installs to the user; use what is already installed or pinned in the project.

## Handling credentials as an agent

- Keep secret values out of the terminal, chat, commit messages, PR text, tickets, logs and repository files. Anything printed enters the model context and the provider's logs. Refer to a secret by name and location (`.env:3 OPENAI_API_KEY`, finding fingerprint).
- When the user needs a value, copy it to the clipboard on macOS or write it to a private file, without printing it:

```sh
kubectl get secret api -n app -o jsonpath='{.data.token}' | base64 --decode | pbcopy
f=$(umask 077 && mktemp /tmp/cred-db_password.XXXXXX) && terraform output -raw db_password > "$f"
```

  On the Mac use `pbcopy`. Elsewhere, `mktemp` exclusively creates a new owner-only file with a random suffix, so no existing path or symlink is reused. Tell the user the exact path `mktemp` returned; never print, `cat` or otherwise read the file back. If the producer fails, tell the user and remove only that file (`rm -- "$f"`); remove it as well once they confirm they have the value. Clipboard managers may keep history; say so when that matters.
- Avoid commands that dump values: `cat .env`, `env`, `printenv`, `docker inspect`, `docker compose config` in any printing form (`--no-interpolate` still shows literal and `env_file` values; `--quiet` only validates), `kubectl get secret -o yaml`, `helm get values`, unredacted scanner output.
- Put no secrets in prompts, system prompts, RAG corpora, memory or test fixtures; tools hold credentials server-side and return only results (OWASP AI Agent Security).

## Where secrets live

- **Source of truth:** a secret manager (cloud, Vault or the on-prem equivalent) with per-secret least privilege, audit logs and automated rotation; prefer dynamic short-lived credentials (OWASP Secrets Management).
- **CI:** OIDC workload identity federation instead of stored cloud keys, and runtime secrets kept out of the pipeline where possible (OWASP).
- **Local dev:** `.env` untracked; commit `.env.example` with names and placeholder values. Ignore `.env` and `.env.*` but keep `!.env.example` in `.gitignore`, and add the same patterns to `.dockerignore` so `COPY . .` cannot bake them in. Ignoring an already-tracked file does not untrack it, and its history still holds the value: treat it as leaked.
- **App config (Python):** `pydantic-settings` with `SecretStr` fields (masked in `repr` and JSON) and `secrets_dir="/run/secrets"` for mounted files. Environment variables and `.env` override the secrets directory, so a stale variable silently shadows a rotated file.
- **Docker build:** `ARG`/`ENV` persist in the image, and `COPY` then `rm` leaves the layer. Use `RUN --mount=type=secret,id=npm_token` with `docker build --secret id=npm_token,env=NPM_TOKEN .` (or `src=<file>`).
- **Compose runtime:** top-level `secrets:` (from `file:` or `environment:`), granted per service, mounted at `/run/secrets/<name>`. `*_FILE` variables work only for images that support that convention. Compose secrets are bind mounts, so protect the host file.
- **Kubernetes:** Secrets sit unencrypted in etcd by default, so enable encryption at rest. `list`/`watch` on Secrets reveals every value, and anyone who can create a pod or Deployment in a namespace can read its Secrets. Mount as files (volume mounts update, env vars and `subPath` mounts do not), reference a Secret only from the container that needs it, and set `immutable: true` for static values. Base64 is not encryption: never commit a plain Secret manifest or secret-bearing Helm values.
- **GitOps choice:** Sealed Secrets suits air-gapped clusters: `kubeseal` encrypts to the controller's public key, the output is safe in git, sealing works offline with `kubeseal --fetch-cert` then `--cert`, the default scope is strict (name plus namespace), and the controller key must be backed up. Renewing the sealing key does not rotate secret values. External Secrets Operator or the Secrets Store CSI driver suit clusters that can reach a store; ESO reads and writes Secrets in all namespaces, so restrict who may reference a `ClusterSecretStore`.

## Scanning

Layers: pre-commit (fast feedback, bypassable with `SKIP=gitleaks` or `--no-verify`), CI (the gate), and GitHub push protection where available. GitHub secret scanning is free on public repos; private and internal repos and repository push protection need GitHub Secret Protection. Push protection blocks only supported, enabled patterns. By default any writer can bypass it with a reason, raising an alert; delegated bypass limits that to named actors who approve others' requests. Note the repository's setting.

**gitleaks** (README: feature complete, security patches only):

```yaml
repos:
  - repo: https://github.com/gitleaks/gitleaks
    rev: v8.24.2  # pin the release tag the team has vetted
    hooks:
      - id: gitleaks
```

The hook runs `gitleaks git --pre-commit --redact --staged --verbose`. The `gitleaks` hook id builds from Go source on first use, which needs network, and pre-commit clones the `repo` to read any hook definition. Offline, define it under `repo: local` with that `entry`, `language: system`, `pass_filenames: false` and a verified local binary: the pinned `gitleaks-system` hook omits `pass_filenames: false`, and `gitleaks git` takes at most one path, so several staged files break it. `gitleaks-docker` runs the untagged `zricethezav/gitleaks` image, not the pinned `rev`.

```sh
out=$(mktemp -d) || exit 1
gitleaks git --redact -f json -r "$out/gitleaks-history.json"
gitleaks dir --redact .
gitleaks git --redact --baseline-path .gitleaks-baseline.json -r "$out/new.json"
```

`dir` also catches untracked files such as `.env`. Create a baseline by running `git` with `--redact` and a report path, and compare with `--redact` too: redacted runs skip the `Secret`/`Match` comparison, but line, file and commit must still match, so working-tree baselines go stale as files change. For accepted history findings, `.gitleaksignore` fingerprints (`commit:file:rule:line`) are stable and contain no value. Configure through `.gitleaks.toml` with `[extend] useDefault = true`, rule-scoped `[[rules.allowlists]]` and `gitleaks:allow` only on fake test values. Exit 1 means leaks or an error.

**TruffleHog** verifies a finding by calling the provider's API with the found credential. That sends the secret off the machine and uses a credential you may have no authority to use, so offline, air-gapped and regulated work uses `--no-verification --no-update`. Every finding is then unverified: keep the default `--results`, because `--results=verified` would hide them all.

```sh
out=$(mktemp -d) || exit 1
meta='{detector: .DetectorName, src: (.SourceMetadata.Data | to_entries[0] | {type: .key, file: .value.file, line: .value.line, commit: .value.commit})}'
(set -o pipefail; trufflehog git file://. --no-verification --no-update --json --fail | jq -c "$meta" > "$out/th.json"); echo "exit $?"
(set -o pipefail; trufflehog filesystem . --no-verification --no-update --json --fail | jq -c "$meta" > "$out/th-fs.json"); echo "exit $?"
```

TruffleHog JSON holds the raw value (`Raw`, `RawV2`); filter it to metadata before writing or printing; without `jq`, use an equivalent filter, never a raw file. `--fail` exits 183 on findings, but a scan with nonfatal source errors and no findings exits 0: read stderr for errors (or `--fail-on-scan-errors` where supported) and report an incomplete scan as incomplete, not clean. Each run makes its own `$out`; remove only that directory (`rm -rf -- "$out"`) after reporting. Use `--trust-local-git-config` only for trusted repos (README), because it reads the repo's own git config instead of a clean clone.

Images: `trivy image --scanners secret --image-config-scanners secret <ref>` also checks build history for leaked `ARG`/`ENV` values.

## Leak response

1. Treat the secret as compromised once it reached any shared place: a remote, CI log, image registry, ticket, chat or LLM prompt.
2. Revoke or rotate at the provider first; GitHub calls revocation the most important step. Where downtime matters, issue the new credential, deploy it, then revoke the old one. The owner acts; the agent prepares the steps.
3. Update every consumer, then review provider and audit logs for use during the exposure window.
4. Clean up afterwards: delete it from code, rebuild and delete affected image tags, purge CI logs. A history rewrite (`git filter-repo --sensitive-data-removal`, version 2.47+) is optional, destructive, needs a force push and the owner's agreement, and does not un-leak: forks, clones, cached views and PR refs keep the value (GitHub Support can purge cached views).
5. Add prevention: a custom scanner rule, push protection, and an incident note.

## Pitfalls

- Secrets in logs: `Authorization` headers, connection strings, tokens, keys (OWASP Logging). Kubernetes audit policy should log Secrets at `Metadata` level only.
- `terraform plan` JSON and rendered `helm template` or `docker compose config` output contain secret values; keep them out of artifacts and the repo.
- A green scan is not proof: scanners miss unstructured passwords and custom formats.

## Verify

`git check-ignore -v .env` matches; `git ls-files | grep -E '(^|/)\.env($|\.)'` lists only examples; scanners report zero new findings against the baseline; `kubectl auth can-i list secrets -n <ns> --as=system:serviceaccount:<ns>:<sa>` is `no` for app accounts; the image secret scan is clean. After rotation the owner confirms the old credential fails. Report which checks ran and which tools were missing.

## Sources

- https://github.com/gitleaks/gitleaks (`README.md`, `.pre-commit-hooks.yaml`, `cmd/git.go`, `cmd/directory.go`, `detect/baseline.go`)
- https://github.com/trufflesecurity/trufflehog (`README.md`, `PreCommit.md`, `main.go`)
- OWASP Cheat Sheets at https://cheatsheetseries.owasp.org/cheatsheets/: Secrets_Management, AI_Agent_Security, Logging, Docker_Security, Kubernetes_Security (each `<name>_Cheat_Sheet.html`)
- https://docs.github.com/en/code-security/secret-scanning/ (`introduction/about-secret-scanning`, `introduction/about-push-protection`, `working-with-secret-scanning-and-push-protection/remediating-a-leaked-secret`)
- https://pre-commit.com/#repository-local-hooks
- https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/removing-sensitive-data-from-a-repository
- https://docs.docker.com/build/building/secrets/
- https://docs.docker.com/compose/how-tos/use-secrets/
- https://docs.docker.com/reference/cli/docker/compose/config/
- https://kubernetes.io/docs/concepts/configuration/secret/
- https://kubernetes.io/docs/concepts/security/secrets-good-practices/
- https://raw.githubusercontent.com/bitnami-labs/sealed-secrets/main/README.md
- https://external-secrets.io/latest/introduction/overview/
- https://pydantic.dev/docs/validation/latest/concepts/pydantic_settings/
- https://pydantic.dev/docs/validation/latest/api/pydantic/types/
- https://trivy.dev/latest/docs/target/container_image/

## Attribution

The gitleaks pre-commit snippet and hook entry are from the gitleaks repository (MIT License, https://github.com/gitleaks/gitleaks).
