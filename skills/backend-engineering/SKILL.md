---
name: backend-engineering
description: "Use when changing backend service contracts, retry ownership, timeouts, cancellation, concurrency or transaction boundaries, especially for double charges, leaked connections or partial writes. HTTP contracts go to api-design."
---

# Engineer the affected service path

## Inputs

Use the requested behavior, actual service/runtime versions, relevant callers, database/external dependencies, existing tests and any measured latency or failure evidence.

## Procedure

1. Trace input through validation, authorization, service logic, dependencies and response. State the changed invariant: for example, “one accepted payment creates at most one charge” or “a cancelled request releases its database connection.” Keep the existing public contract unless the task changes it.
2. Choose synchronous or asynchronous execution from the real dependency APIs and workload. Async I/O does not make CPU work cheaper. Identify blocking calls on an event loop, bounded worker capacity, queue limits and overload behavior before adding concurrency.
3. Assign a deadline to the operation and allocate time to its dependencies. Propagate cancellation where supported, close streams/connections in cleanup paths and inspect what continues after the caller disconnects. Use structured task ownership rather than untracked background work. Match cancellation semantics to the installed runtime.
4. Locate every retry layer: caller, SDK, queue, service and database transaction. Choose the layer that understands the operation's effect. Bound attempts and total elapsed time, use appropriate backoff, and honor provider retry signals. A timeout after a write leaves an uncertain outcome; resolve that through idempotency or an operation record before repeating the effect.
5. Define the transaction boundary and concurrent invariant. Check uniqueness, locking/isolation, partial failures and what happens if a process exits between database and external effects. Reuse an existing outbox or deduplication mechanism where appropriate; do not add one without an actual consistency requirement.
6. Bound input/output size, pagination, batching and connection use. Investigate measured query or allocation costs on the affected path. Add telemetry only where it distinguishes the relevant failure or explains resource use.

## Output and useful checks

Implement the narrow change and document any altered contract or operational assumption in the existing project location. Select checks that exercise the changed invariant: duplicate delivery, timeout after acceptance, cancellation, contention or partial failure as relevant. Report observed effects rather than equating a successful HTTP response with durable correctness.

Use api-design for HTTP contracts, api-connector-builder for provider integration, postgres and database-migrations for database detail, and observability-and-instrumentation for telemetry. Use pydantic or building-pydantic-ai-agents only when the actual stack requires them.

## Primary references

- [HTTP semantics and idempotent methods](https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2.2).
- [Python task ownership and cancellation](https://docs.python.org/3/library/asyncio-task.html).
- [PostgreSQL transaction isolation](https://www.postgresql.org/docs/current/transaction-iso.html).

For version-dependent APIs, select the documentation matching the project.
