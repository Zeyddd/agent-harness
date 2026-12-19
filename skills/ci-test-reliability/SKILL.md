---
name: ci-test-reliability
description: "Diagnose CI flakiness, fixture collisions, async teardown and shared test resources when a suite changes behavior under concurrency. Owner of why a suite behaves differently under concurrency, on any runner; Playwright data and setup go to playwright-fixtures."
---

Record the failing command, commit, worker count, seed and first failed assertion. Read the project's CI job, test runner configuration and fixture setup to locate every boundary that can run concurrently. Running two jobs on the same runner can collide even with per-process isolation.

For each shared port, file, database, clock, environment variable or subprocess, identify its owner, allocator, readiness signal and teardown. Bind directly to port zero or create an exclusive temporary directory. Create per-test namespaces for external state. Register cleanup as soon as acquisition succeeds and wait until the owner has actually stopped. A health check should observe the behavior the test depends on, including seeded data where relevant.

Reproduce the original worker count and run a discriminating comparison (isolated namespace, slower teardown or conflicting jobs). Make the smallest fixture change that explains that difference. Repeat the original competing cases together. Report the number of runs, timeouts and remaining uncertainty. Raising retries or serializing the whole suite requires evidence that the feature inherently demands serialization.

For specific communication-channel, subprocess and clock symptoms, read [CI flake diagnosis](references/ci-flake-diagnosis.md). Upstream examples use DeepSeek-specific commands. Substitute the target project's runner and actual topology.
