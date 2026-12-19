---
name: delivery-pipeline
description: "CI/CD pipeline, quality gates, deployment, release rollout, rollback and readiness checks: sets up or changes the project's existing build, test and release automation and its recovery plan. Use when CI or a deployment path changes; not for ordinary source edits."
disable-model-invocation: true
---

# Deliver through the project's own pipeline and recovery contract

## When to use

- Adding, changing or repairing CI checks, workflow files or the build-to-release path.
- Preparing a release, choosing a rollout strategy, adding a readiness/health check or writing a rollback plan.
- Diagnosing a failing pipeline stage (use ci-test-reliability when the failure is flakiness or shared test resources).

Not for: ordinary source edits that already pass the existing gates, or adding CI, containers or a new orchestrator merely because this guide exists. Use database-migrations for the schema/data rollout itself, docker-patterns for container specifics, and slo-architect for alert objectives.

## Procedure

1. **Inspect what exists.** Read the current CI config, required status checks, build/artifact pipeline, hosting platform, runtime configuration, health checks, traffic routing, release approvals and who owns deployment. Reuse that controller and platform unless a migration is in scope.
2. **Choose gates from the changed contract.** Order checks cheapest-first so failures surface early: format/lint, type check, unit tests, build, integration tests against real dependencies, end-to-end on the affected journey, dependency/security audit, size budgets. Keep repository-required gates; add a gate only when it protects a behavior this change can break. Fix real failures rather than disabling, skipping or retrying a test until it passes.
3. **Build once, promote the same artifact.** Use an immutable identity (digest or commit-derived version) and reproducible inputs through every environment; a mutable tag such as `:latest` or `v2` does not establish what was deployed.
4. **Pick the release strategy from requirements**, not habit: rolling, blue/green, canary or a simple replace, based on traffic, version coexistence and recovery needs. State which application and migration versions can run at the same time. A feature flag can decouple deploy from release; give each flag an owner and a removal date.
5. **Make readiness real.** A readiness check performs the dependency check it claims and reports the observed status; never return a fabricated latency or a static "ok". Keep liveness limited to the process itself: Kubernetes restarts a container that fails liveness but only removes a not-ready pod from Service endpoints, so a liveness probe that checks a database turns a downstream outage into cascading restarts. Keep detailed health data off public endpoints.
6. **Write the recovery plan before a consequential release:** the previous usable artifact, the traffic or flag reversal, schema compatibility and the data recovery boundary. Application rollback does not undo database changes.
7. **Verify on an authorized target.** Smoke-test the changed user or service path, watch error rate and latency for a bake window long enough to exercise that path, and record what was actually observed.

## Decision rules and defaults

- **Secrets:** CI uses its own test credentials from the CI secret store; production secrets stay in the deployment platform or vault and are not available to PR workflows. Commit `.env.example`, never `.env`.
- **Untrusted input in workflow scripts:** pass expressions such as PR titles, branch names or dispatch inputs through an intermediate environment variable, not `${{ }}` interpolation inside `run:`, because interpolation is a script-injection path.
- **Third-party actions:** pin to a full-length commit SHA from the action's own repository; set `permissions:` to the minimum (default `contents: read`).
- **Privileged triggers:** avoid `pull_request_target` and `workflow_run` with untrusted PR code; they are privileged and can reach secrets and a write-scoped token.
- **Prisma:** `prisma migrate resolve --rolled-back` only marks the migration record so it can be retried; it runs no reverse SQL. Partially applied steps must be reverted by reviewed SQL or a forward repair, then resolved with `--rolled-back` or `--applied`.
- **Slow pipeline**, in order of usual impact: cache the package manager's cache (not `node_modules`), split independent jobs to run in parallel, path-filter jobs unrelated to the change, shard large suites, move slow non-blocking suites to a schedule, then larger runners.

Minimal GitHub Actions shape (adapt to the real stack and existing workflow):

```yaml
name: CI
on:
  pull_request:
  push:
    branches: [main]
permissions:
  contents: read
jobs:
  quality:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@<full-commit-sha>
      - uses: actions/setup-node@<full-commit-sha>
        with: { node-version-file: .nvmrc, cache: npm }
      - run: npm ci
      - run: npm run lint
      - run: npm run typecheck
      - run: npm test
      - run: npm run build
```

`typecheck` is a project script such as `tsc --noEmit` backed by the lockfile's `typescript`; `npx tsc` in CI installs whatever package is missing without prompting.

For integration tests, run the real dependency as a service container with a health check (for example `pg_isready`) and read its password from a CI secret.

Rollback workflow input passed safely:

```yaml
on:
  workflow_dispatch:
    inputs:
      version: { description: Version to restore, required: true }
jobs:
  rollback:
    runs-on: ubuntu-latest
    environment: production   # deployment branches: main only
    steps:
      - env: { VERSION: "${{ inputs.version }}" }
        run: '[[ "$VERSION" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "invalid version: $VERSION" >&2; exit 1; }'
      - uses: actions/checkout@<full-commit-sha>
        with: { ref: "refs/tags/${{ inputs.version }}", fetch-depth: 0 }
      - env: { VERSION: "${{ inputs.version }}" }
        run: |
          git merge-base --is-ancestor HEAD refs/remotes/origin/main || { echo "$VERSION is not on main" >&2; exit 1; }
          ./scripts/rollback.sh "$VERSION"
```

A dispatch runs the workflow and script from whatever branch or tag the caller picks, so restrict the `production` environment's deployment branches to `main`; a job dispatched from any other ref is then refused the environment and its secrets. Validate the input first, check out the release tag (protect `v*` tags with a ruleset), confirm its commit is on `main`, and only then run that reviewed revision's script. A hosted runner starts empty, so nothing else is on disk.

## Feeding CI failures back

Read the failing job log and the failing command as data first. Reproduce locally with the same command only for a trusted revision, since install and test steps run the revision's package scripts and wrappers with your credentials. Reproduce a contributor-controlled revision only in a disposable environment with no credentials or secrets and only the network it needs. Fix the cause and rerun that check before proposing the change again. Lint and type errors point to a location; test failures go through the Bug fix playbook in poteto-mode; build errors usually trace to config or dependency drift.

## Pitfalls

- Preparing pipeline files does not authorize running a deployment, migration, DNS change or production fault injection. Run only checks and releases already authorized; propose merge-protection or required-check changes to the user rather than applying them.
- A green pipeline proves only the checks it ran; a staging deploy without exercising the changed path proves little.
- A down migration or "rolled back" marker is not proof that data is recoverable.
- Example versions, runners and Vercel/Netlify commands in third-party guides are illustrations; match the project's platform and its current documentation.

## Verify

- The required and consequential checks for the actual stack run on the relevant PR and release events, and a required failure blocks promotion as repository policy defines.
- Secrets come from the secret store; no secret is printed or committed.
- The artifact identity, target, checks actually observed, rollback path and unresolved recovery limits are reported, and work stops at the agreed acceptance criteria.

## Sources

- https://docs.github.com/en/actions/reference/security/secure-use
- https://docs.npmjs.com/cli/v11/commands/npm-exec/
- https://github.com/actions/checkout
- https://kubernetes.io/docs/concepts/configuration/liveness-readiness-startup-probes/
- https://www.prisma.io/docs/orm/prisma-migrate/workflows/patching-and-hotfixing

## Attribution

Merged from two MIT-licensed skills, with corrections and scope narrowing made locally:

- `deployment-patterns`, adapted from ECC by Affaan Mustafa (MIT), https://github.com/affaan-m/ECC/blob/ef648e01899ba3e8dc6371642deaaf64b4477775/skills/deployment-patterns/SKILL.md
- `ci-cd-and-automation`, from agent-skills by Addy Osmani (MIT), https://github.com/addyosmani/agent-skills/blob/e997ac5b9a74eab332d5e9793bb38a38c8cfdd74/skills/ci-cd-and-automation/SKILL.md
