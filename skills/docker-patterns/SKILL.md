---
name: docker-patterns
description: "Use when changing Dockerfiles, Compose or existing container deployments, debugging failed builds or runtime differences, or shrinking images. For security reviews or hardening see container-infra-hardening."
metadata:
  origin: "ECC; user-owned Codex adaptation"
  source_commit: "ef648e01899ba3e8dc6371642deaaf64b4477775"
  source_url: "https://github.com/affaan-m/ECC/blob/ef648e01899ba3e8dc6371642deaaf64b4477775/skills/docker-patterns/SKILL.md"
  source_sha256: "2a880cf2f6401874151daa9bcc0eacd10cf79f5f48b97f98e93a877a8f3fd12b"
---

# Containers that fit the existing project

Inspect the current Dockerfile, Compose merge behavior, runtime user, build context, target platform and deployment environment. Keep existing orchestration when suitable; Compose is not categorically forbidden in production. Do not install an ECC harness or replace the host's native workflow.

Use reproducible base/dependency inputs and multi-stage builds where they reduce the delivered image; evaluate digest pinning and update maintenance. Set a narrow build context and `.dockerignore`; never bake credentials or private local configuration into layers or pass secrets through ordinary build ARG/ENV. Use supported build/runtime secret mechanisms.

For local services, publish only needed ports and bind to loopback when remote access is not required. Separate development bind mounts, hot-reload commands and exposed database ports from production configuration. Inspect the fully merged `docker compose config` before assuming an override removed a volume, port or command; merge semantics can preserve development settings. Treat rendered config as potentially secret-bearing and do not dump it into reports.

Run with an appropriate non-root identity and least privilege where compatible. Select read-only filesystems, capability restrictions, resource limits, health checks, signal handling and persistence from the workload. Do not change host security controls to make a build work.

Validate configuration/build and the relevant service path with available tooling and authorized targets. Linux containers do not prove native macOS/Windows behavior. Distinguish temporary containers from persistent volumes; cleanup such as `docker compose down -v` destroys data and requires explicit authority. Stop at the required working slice instead of adding an orchestrator or infrastructure stack speculatively.

Adapted from Affaan Mustafa / ECC at the pinned source above. Corrections and scope narrowing are local; see LICENSE for the upstream MIT notice.
