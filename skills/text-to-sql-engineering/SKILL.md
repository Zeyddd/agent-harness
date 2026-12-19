---
name: text-to-sql-engineering
description: "Use to turn a plain-language question into SQL or validate SQL generated from one. Check business meaning, the real schema, caller permissions and actual results."
---

# Produce the intended database result

## Inputs

Use the user's question, authorized database/schema, business definitions, caller identity, connection role, relevant table relationships and existing query/evaluation tooling. Identify the actual database dialect and version.

## Procedure

1. Resolve the intended measure, population, time interval, timezone, grouping and output granularity. Reuse established definitions of terms such as active customer or net revenue. Ask only about ambiguity that materially changes the result; do not silently choose an attractive interpretation.
2. Ground generation in the authorized schema and relevant examples. Inspect keys, join cardinality, null behavior, units, status fields and time columns. Provide enough metadata for the question without exposing unrelated schemas or sensitive sample values.
3. Enforce authority through the database and application execution layer. Use the intended least-privilege role and applicable tenant/object controls. For read-only questions, combine appropriate grants with read-only transaction controls where supported. Review privileged functions and other routes that can perform effects. A prompt rule or a leading SELECT string is insufficient.
4. Validate the generated statement against the permitted operation and dialect before execution. Bind data values through the driver; identifiers require trusted schema resolution or a controlled allowlist. Apply request-scoped timeouts and result limits. A row limit does not bound scan cost. Use safe plan inspection when it resolves a concrete performance risk; EXPLAIN ANALYZE executes the query.
5. Trace retries across the model, tool, driver and database. Distinguish syntax repair from permission denial, missing business definitions and transient execution failure. Bound repair attempts and elapsed time; do not evade denied access or repeat an uncertain state-changing effect.
6. Check meaning using returned values and small representative fixtures: duplicate joins, excluded statuses, nulls, date boundaries, empty results and unauthorized rows as relevant. Compare expected results rather than exact SQL spelling. Equivalent SQL can be correct; executable SQL can be wrong.

## Output

Return the requested result with the material assumptions, relevant query/provenance and evidence limits. Preserve diagnostic identifiers while minimizing retained sensitive rows. For implementation work, add the cases that expose the observed error to the existing evaluation path.

Use postgres for PostgreSQL detail, backend-engineering for execution lifecycle, security-change-review for changed authority and evals-start (its write-code-eval reference) for result-based grading. Framework guidance belongs to building-pydantic-ai-agents or ai-sdk only when already relevant.

## Primary references

- [OWASP parameterization and allowlists](https://cheatsheetseries.owasp.org/cheatsheets/SQL_Injection_Prevention_Cheat_Sheet.html).
- [PostgreSQL row security and bypass roles](https://www.postgresql.org/docs/current/ddl-rowsecurity.html).
- [PostgreSQL transaction access modes](https://www.postgresql.org/docs/current/sql-set-transaction.html).
- [PostgreSQL connection and statement limits](https://www.postgresql.org/docs/current/runtime-config-client.html).

Apply equivalent controls from the installed database's documentation.
