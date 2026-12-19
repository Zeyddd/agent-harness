---
name: container-infra-hardening
description: "Hardens and scans Dockerfiles, images, Compose, Kubernetes/Helm manifests and Terraform: non-root that actually starts, read-only root, dropped capabilities, digest pins, RBAC, default-deny NetworkPolicy, rendered and offline Trivy/Checkov scans, exploitability triage. Report-only by default."
disable-model-invocation: true
---

# Harden and scan containers and infrastructure code

## When to use

Use to review or harden a Dockerfile, image, Compose file, Kubernetes manifests, Helm chart or Terraform, or to run Trivy or Checkov, including air-gapped. Not for debugging a rollout, Terraform state work or secret storage (`secrets-management`).

Report-only by default: each finding gives file:line or rendered resource, rule ID, evidence and the precondition to exploit it. Change manifests only when the user asks. Propose missing scanners. `terraform plan`, cluster commands and Docker Bench (needs host-level privileged access) need the user's go-ahead.

## Procedure

1. Inventory Dockerfiles, Compose files, charts with per-environment values, Kustomize overlays and Terraform roots. Record the target Kubernetes version, the CNI and whether it enforces NetworkPolicy, namespace Pod Security labels and any admission policy (Kyverno, Gatekeeper, ValidatingAdmissionPolicy).
2. Render what will actually be applied into a fresh owner-only directory (`out=$(mktemp -d)`), since rendered output can contain secret values; report redacted findings and remove only `$out` afterwards:
   - Helm: `helm template api ./charts/api -f values-prod.yaml --kube-version 1.31.0 > "$out/prod.yaml"`, once per environment. Checkov's own Helm rendering uses default values.
   - Compose: `docker compose -f compose.yaml -f compose.prod.yaml config --quiet` validates; to review, print only needed fields so environment values stay out of tool output: `docker compose -f compose.yaml -f compose.prod.yaml config --format json | jq '.services | map_values({image, user, read_only, privileged, network_mode, cap_add, cap_drop, security_opt, ports, volumes, mem_limit, cpus, pids_limit})'` (interpolated, so ports are effective). Neither Trivy nor Checkov scans Compose, so review the rendered model by hand.
   - Kustomize: `kubectl kustomize overlays/prod > "$out/kustomize-prod.yaml"` only if every input of it and each kustomization it reaches (resources, components, patches, generator and transformer files, crds, openapi) is an existing local path (`github.com/org/repo//dir` is remote), or with networking disabled (Linux `unshare -rn`); else skip and report it.
   - Terraform: scan HCL statically; scan a plan (`terraform show -json tfplan.binary > "$out/tfplan.json"`) to catch computed values.
3. Review against the checklists, run the scanners, triage, report.

## Image and Dockerfile

- Use a minimal trusted base and a multi-stage build so compilers and package managers stay out of the runtime image.
- Pin by digest (`FROM python:3.12-slim@sha256:<digest>`) with an updater (Dependabot or Renovate) and regular `--pull` rebuilds: a digest pin opts out of automatic security fixes, which the updater restores.
- Set a numeric non-root user, `USER 10001:10001`, that owns only the paths the app writes. Kubernetes `runAsNonRoot` checks the effective `runAsUser` when set; otherwise it reads the image `USER` and refuses a name (`image has non-numeric user`) or root (`CreateContainerConfigError`).
- Prove the image starts hardened before recommending the manifest:

```sh
docker inspect --format '{{.Config.User}}' api:dev
docker run --rm --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges --user 10001:10001 -p 127.0.0.1:8080:8080 api:dev
```

  Typical failures: a port below 1024 (listen on 8080 instead of adding `NET_BIND_SERVICE`), writes to caches or the app directory (mount `tmpfs`/`emptyDir` there), root-owned 0600 files.
- `COPY` rather than `ADD`; no `curl | sh`; no secrets in `ARG`, `ENV` or layers; `.dockerignore` excludes `.env` and `.git` (OWASP Docker).

## Compose runtime

`user: "10001:10001"`, `read_only: true` with `tmpfs: [/tmp]`, `cap_drop: [ALL]` plus only required `cap_add`, `security_opt: [no-new-privileges:true]`, `mem_limit`, `cpus` and `pids_limit` (keep them equal to any `deploy.resources.limits`), `image: name@sha256:<digest>`. Flag `privileged: true`, `network_mode: host`, mounts of `/var/run/docker.sock` (root on the host even read-only), and ports published on all interfaces for internal services: Docker's iptables rules bypass UFW, so bind `127.0.0.1:` where only local access is meant.

## Kubernetes workloads

Meet the Pod Security Standards Restricted profile, and add what it omits:

```yaml
spec:
  automountServiceAccountToken: false
  securityContext:
    runAsNonRoot: true
    runAsUser: 10001
    runAsGroup: 10001
    seccompProfile: {type: RuntimeDefault}
  containers:
    - name: api
      image: registry.internal/api@sha256:<digest>
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities: {drop: ["ALL"]}
      resources:
        requests: {cpu: 100m, memory: 256Mi}
        limits: {cpu: "1", memory: 512Mi}
      volumeMounts: [{name: tmp, mountPath: /tmp}]
  volumes: [{name: tmp, emptyDir: {}}]
```

- Restricted forbids privileged containers, host namespaces, `hostPath`, `hostPort`, privilege escalation and added capabilities other than `NET_BIND_SERVICE`, and requires seccomp `RuntimeDefault` or `Localhost`. `readOnlyRootFilesystem` is in no profile, so enforce it with admission policy; it does not make volumes read-only.
- Label namespaces `pod-security.kubernetes.io/enforce: restricted` with `enforce-version` pinned, plus `warn` and `audit`. Enforce rejects pods, not Deployments, so check ReplicaSet events when pods never appear.
- One ServiceAccount per app; mount its token only when the app calls the API. Set namespace defaults with LimitRange and ResourceQuota.

## RBAC

Use namespaced RoleBindings, no wildcards, no `cluster-admin` or `system:masters` for workloads. Report these as privilege-escalation grants, not routine findings: `get`/`list`/`watch` on Secrets (list returns values); creating pods or workloads (mounts any Secret and runs as any ServiceAccount in the namespace); creating PersistentVolumes (`hostPath`); any verb on `nodes/proxy`, even `get` (kubelet exec that bypasses audit and admission); `escalate`, `bind`, `impersonate`; `create` on `serviceaccounts/token`; CSR create plus approval; control of admission webhooks; `patch` on Namespaces (relabels Pod Security and NetworkPolicy selectors). Check with `kubectl auth can-i --list -n <ns> --as=system:serviceaccount:<ns>:<sa>`.

## NetworkPolicy

Policies only work when the CNI enforces them; confirm that first. Start each namespace with a default deny for both directions, then add allows, including DNS egress:

```yaml
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata: {name: default-deny-all}
spec:
  podSelector: {}
  policyTypes: [Ingress, Egress]
```

Policies are additive allow-lists, and a connection needs egress allowed at the source and ingress at the destination. `namespaceSelector` and `podSelector` in one `from` item are ANDed; as separate items they are ORed. The API has no explicit deny, FQDN rules, TLS, logging or cluster-wide defaults; use CNI-specific policy when those matter.

## Scanners

```sh
trivy image --image-config-scanners misconfig,secret --format json registry.internal/api@sha256:<digest> > "$out/trivy-image.json"
trivy convert --severity HIGH,CRITICAL --format table "$out/trivy-image.json"   # triage view only
trivy image --input "$archive"   # user-supplied or staged tarball
trivy config --helm-values values-prod.yaml ./charts/api
trivy config "$out"
trivy fs --scanners vuln,misconfig,secret .
checkov -d . --skip-framework helm,kustomize --skip-download -o json > "$out/ck-repo.json" 2>>"$out/ck.log"
checkov -f "$out/prod.yaml" -f "$out/kustomize-prod.yaml" --framework kubernetes --skip-download -o json > "$out/ck-k8s.json" 2>>"$out/ck.log"
checkov -f "$out/tfplan.json" --repo-root-for-plan-enrichment . --skip-download -o json > "$out/ck-plan.json" 2>>"$out/ck.log"
jq '[.] | flatten | .[] | .results.failed_checks[]? | {check_id, resource, file_path, file_line_range}' "$out"/ck-*.json
```

Checkov reports quote source, so both streams go to `$out` and only the four fields above are shown; the Trivy JSON stays unfiltered.

Add `--exit-code 1` (Trivy) for a CI gate. Checkov `--create-baseline` (with `-d`) and `--baseline .checkov.baseline` report only new failures. Trivy ignores live in `.trivyignore` or inline `trivy:ignore:<id>` comments, which accept an `:exp:yyyy-mm-dd` expiry; Checkov uses `--skip-check <ID>`.

**Air-gapped Trivy.** On a connected host: `trivy image --cache-dir ./trivy-cache --download-db-only` and `--download-java-db-only`, or mirror `ghcr.io/aquasecurity/trivy-db:2`, `trivy-java-db:1` and `trivy-checks:1` into an internal registry and pass `--db-repository`, `--java-db-repository` and `--checks-bundle-repository`. Offline, run with `--cache-dir <dir> --skip-db-update --skip-java-db-update --skip-check-update --offline-scan --skip-version-check --disable-telemetry`. Embedded checks date from the Trivy release and a stale DB under-reports. Checkov runs offline with `--skip-download`, without `--download-external-modules` and with `--skip-framework helm,kustomize` (its Helm and Kustomize runners can fetch remote charts and bases); scan rendered output instead and report anything left unscanned.

## Triage by exploitability

1. Directly exploitable configuration first: privileged or host-namespace pods, `hostPath` or the Docker socket, escalation-grade RBAC, internal services on public addresses, IaC opening admin ports or storage to the internet.
2. Vulnerabilities with a fix available, in a package the running service loads, on a network-facing path. A vulnerable library the binary never uses is a false positive. A CVE without a vendor fix still counts when reachable: decide by reachability and mitigations, keep the unfiltered inventory, and record exceptions with reason, owner and expiry (`--ignore-status`, VEX).
3. Defence-in-depth gaps: read-only root, seccomp, limits, digest pins.

Choose controls by threat model (Kubernetes blog on the NSA/CISA guide).

## Verify

Re-scan and confirm the finding is gone; start the hardened container and hit its health endpoint; with cluster access and the user's go-ahead, `kubectl apply --dry-run=server` the rendered manifests into a namespace enforcing Restricted; workloads get only warnings, so also dry-run a Pod built from each pod template. Report scanner versions, DB dates, which files were rendered with which values, and what was not checked.

## Sources

- https://kubernetes.io/blog/2021/10/05/nsa-cisa-kubernetes-hardening-guidance/
- https://kubernetes.io/docs/ : `concepts/security/` (`pod-security-standards`, `pod-security-admission`, `rbac-good-practices`), `concepts/services-networking/network-policies/`, `reference/kubectl/generated/` (`kubectl_auth/kubectl_auth_can-i`, `kubectl_apply`)
- OWASP Cheat Sheets at https://cheatsheetseries.owasp.org/cheatsheets/: Docker_Security, Kubernetes_Security (each `<name>_Cheat_Sheet.html`)
- https://docs.docker.com/ : `build/building/best-practices/`, `reference/compose-file/container-spec/`, `reference/cli/docker/compose/config/`
- https://devblogs.microsoft.com/dotnet/running-nonroot-kubernetes-with-dotnet/
- https://github.com/docker/docker-bench-security (README)
- https://helm.sh/docs/helm/helm_template/
- https://trivy.dev/latest/docs/ : `target/container_image/`, `scanner/misconfiguration/`, `references/configuration/cli/` (`trivy_image`, `trivy_config`, `trivy_convert`), `advanced/air-gap/`, `advanced/self-hosting/`
- https://www.checkov.io/ : `2.Basics/CLI%20Command%20Reference.html`, `7.Scan%20Examples/` (`Helm.html`, `Terraform%20Plan%20Scanning.html`); https://github.com/bridgecrewio/checkov (`checkov/kustomize/runner.py`)

## Attribution

The default-deny NetworkPolicy is adapted from the Kubernetes documentation (CC BY 4.0, https://kubernetes.io/docs/concepts/services-networking/network-policies/).
