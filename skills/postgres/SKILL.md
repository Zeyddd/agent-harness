---
name: postgres
description: "PostgreSQL schema design, SQL queries, indexes, EXPLAIN plans, connection pooling, locking, RLS and pgvector vector search (references/pgvector.md): inspects the real version, schema and plans before changing anything, then applies per-topic rule files. Use for any Postgres database work, from one column to a slow query."
license: MIT
metadata:
  author: supabase
  version: "1.1.1"
  organization: Supabase
  date: January 2026
  abstract: Comprehensive Postgres performance optimization guide for developers using Supabase and Postgres. Contains performance rules across 8 categories, prioritized by impact from critical (query performance, connection management) to incremental (advanced features). Each rule includes detailed explanations, incorrect vs. correct SQL examples, query plan analysis, and specific performance metrics to guide automated optimization and code generation.
---

# Supabase Postgres Best Practices

Comprehensive performance optimization guide for Postgres, maintained by Supabase, with a safety procedure for working against a real database. Contains rules across 8 categories, prioritized by impact to guide query optimization and schema design for Postgres running anywhere.

## Work safely against a real database

Follow this before applying any rule file. The rule files show patterns; this section decides whether and how to apply them to the actual database.

1. **Inspect first.** Read the PostgreSQL version (`SELECT version();`), the relevant schema, existing indexes and constraints, access patterns, approximate row counts and the current query plan. Rules and syntax vary by version and installed extensions.
2. **Plan before executing.** Run plain `EXPLAIN` first. `EXPLAIN ANALYZE` actually executes the statement: a `SELECT` discards its output, but other side effects happen as usual, and profiling adds load. For `INSERT`, `UPDATE`, `DELETE`, `MERGE` or `CREATE TABLE AS`, wrap it as `BEGIN; EXPLAIN ANALYZE ...; ROLLBACK;`, and run it on a write or production target only with applicable authorization.
3. **Choose indexes from the workload**, not from a template: the actual predicates, joins and ordering of the queries that matter. B-tree for equality/range/order, composite keys for combined predicates and stable pagination, partial indexes for a selective predicate, GIN for supported JSONB/array/full-text operators, BRIN only when physical order correlates with the column. Weigh write and storage cost and remove redundant indexes. A covering index enables an index-only scan only when the visibility map and the plan allow it.
4. **Keep domain and compatibility** when choosing identifiers (bigint or UUID; random UUIDs are not universally wrong), numeric precision, timestamps and nullability. Keyset pagination needs a matching index and a deterministic tie-breaker; it is not O(1) for every query.
5. **Least privilege and isolation.** Use parameterized SQL and the narrowest role that works. For multi-tenant data, review RLS roles and policies and test negative cross-tenant cases. Supabase snippets that use `auth.uid()` are Supabase-specific; on plain PostgreSQL, derive the tenant or user from a trusted session setting or role. For queue claims, use a transaction, an eligible-row condition and `FOR UPDATE SKIP LOCKED`, with lease and recovery semantics when workers can die.
6. **Bound every session.** Set `statement_timeout`, `lock_timeout` and `idle_in_transaction_session_timeout` per role, session or transaction (`SET LOCAL`), not in `postgresql.conf`, which affects all sessions. When `statement_timeout` is set, a `lock_timeout` at or above it never fires first. Size pooling to the actual application and pooler mode.
7. **Ask before operational changes.** `ALTER SYSTEM`, `CREATE EXTENSION`, granting or revoking privileges, and production memory or connection settings each need a stated operational requirement and the user's authorization; rule files that show them are proposals, not steps to run.
8. **Validate and report honestly.** Check changed queries and data invariants with the project's tooling, and report measured plans and timings separately from recommendations. Use the database-migrations guide for the rollout of schema changes.

## When to Apply

Reference these guidelines when:
- Writing SQL queries or designing schemas
- Implementing indexes or query optimization
- Reviewing database performance issues
- Configuring connection pooling or scaling
- Optimizing for Postgres-specific features
- Working with Row-Level Security (RLS)
- Adding vector similarity search with pgvector (read references/pgvector.md)

## Rule Categories by Priority

| Priority | Category | Impact | Prefix |
|----------|----------|--------|--------|
| 1 | Query Performance | CRITICAL | `query-` |
| 2 | Connection Management | CRITICAL | `conn-` |
| 3 | Security & RLS | CRITICAL | `security-` |
| 4 | Schema Design | HIGH | `schema-` |
| 5 | Concurrency & Locking | MEDIUM-HIGH | `lock-` |
| 6 | Data Access Patterns | MEDIUM | `data-` |
| 7 | Monitoring & Diagnostics | LOW-MEDIUM | `monitor-` |
| 8 | Advanced Features | LOW | `advanced-` |

## How to Use

Read individual rule files for detailed explanations and SQL examples:

```
references/query-missing-indexes.md
references/query-partial-indexes.md
references/_sections.md
```

Each rule file contains:
- Brief explanation of why it matters
- Incorrect SQL example with explanation
- Correct SQL example with explanation
- Optional EXPLAIN output or metrics
- Additional context and references
- Supabase-specific notes (when applicable)

## pgvector pointers

For vector similarity search, embeddings, HNSW or IVFFlat indexes, halfvec, quantization, filtered search and bulk loading, read [pgvector](references/pgvector.md) first. The points below are a short summary from the pgvector README; check them against the installed extension version.

- The extension is named `vector` (`CREATE EXTENSION vector;`, which needs approval as above).
- Index one operator class per distance you query: `vector_l2_ops` for `<->`, `vector_cosine_ops` for `<=>`, `vector_ip_ops` for `<#>` (which returns the negative inner product).
- HNSW gives better speed-recall than IVFFlat, builds slower and uses more memory, and can be created on an empty table; tune recall with `hnsw.ef_search`. IVFFlat builds faster and smaller, should be created after the table has data, and is tuned with `lists` and `ivfflat.probes`.
- Filters apply after the approximate index scan, so filtered queries can return fewer rows than requested. Use iterative index scans (pgvector 0.8.0+), or a B-tree/partial index or partitioning for highly selective filters.
- Measure recall against exact search on representative queries before and after changing index parameters.

## References

- https://www.postgresql.org/docs/current/
- https://www.postgresql.org/docs/current/sql-explain.html
- https://www.postgresql.org/docs/current/runtime-config-client.html
- https://github.com/pgvector/pgvector
- https://supabase.com/docs
- https://wiki.postgresql.org/wiki/Performance_Optimization
- https://supabase.com/docs/guides/database/overview
- https://supabase.com/docs/guides/auth/row-level-security

## Attribution

The rule files and the rest of this package are by Supabase (MIT), https://github.com/supabase/agent-skills. The "Work safely against a real database" procedure is adapted from `postgres-patterns` in ECC by Affaan Mustafa (MIT), https://github.com/affaan-m/ECC/blob/ef648e01899ba3e8dc6371642deaaf64b4477775/skills/postgres-patterns/SKILL.md, with local corrections and additions from the PostgreSQL documentation.
