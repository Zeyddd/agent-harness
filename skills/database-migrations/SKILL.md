---
name: database-migrations
description: "Database migration authoring and review: plans one schema or data change for safe rollout (expand, compatible writes, batched backfill, read switch, later contract) with lock, index-build and recovery checks. Use when writing or reviewing a migration or backfill, not for sunsetting a feature."
metadata:
  origin: "ECC; user-owned Codex adaptation"
  source_commit: "ef648e01899ba3e8dc6371642deaaf64b4477775"
  source_url: "https://github.com/affaan-m/ECC/blob/ef648e01899ba3e8dc6371642deaaf64b4477775/skills/database-migrations/SKILL.md"
  source_sha256: "dad2f1964295eee14a96e06213ce3f60992bbcdc1f37a50c828bbc2e1abd79dd"
---

# Safe schema and data rollout

Inspect the actual database/version, migration runner, transaction behavior, deployment order, table size and readers/writers. Keep applied migrations immutable according to project policy. Separate schema expansion, data movement and contraction when their locking or rollout requirements differ; small atomic changes can remain one migration when the runner and database support them.

For a renamed or replaced field that must coexist with old callers:

1. Expand the schema with a compatible nullable/defaulted field.
2. Deploy compatible writers before backfill. When old and new processes coexist, ensure every relevant write path keeps the new representation consistent, using the project's dual-write or equivalent mechanism. Reads can retain a fallback during transition.
3. Backfill in bounded, restartable batches with a stable cursor. Account for concurrent writes and verify completeness; a predicate must stop matching after progress, including null/blank transformations.
4. Switch reads after checking the new data and all relevant writers. Observe the real error/latency and data invariants.
5. Remove old write/read paths only after the compatibility window and dependent jobs/clients are accounted for.
6. Contract the old schema in a later authorized migration. Record the recovery boundary, especially irreversible data loss.

PostgreSQL ADD COLUMN still acquires a lock even when the version/default avoids a table rewrite. Evaluate lock duration, timeouts and workload. CREATE INDEX CONCURRENTLY requires runner support outside a transaction block and can leave invalid indexes after failure; inspect state before retrying.

Use the project's migration checks and a suitable local/test dataset to validate both schema and data invariants. Production changes, restores and destructive contractions require the relevant authorization. A down migration or metadata marker is not proof that data can be recovered. Report untested production-size/lock behavior honestly.

Adapted from Affaan Mustafa / ECC at the pinned source above. Corrections and scope narrowing are local; see LICENSE for the upstream MIT notice.
