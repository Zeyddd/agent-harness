---
name: playwright-fixtures
description: "Playwright test data, fixtures, setup and teardown, and diagnosing flaky or failing Playwright tests (traces, UI mode, state isolation, CI-only failures). Use for missing CMS seeds, parallel test contamination, order dependence or retry-only passes. Suite-wide concurrency on other runners goes to ci-test-reliability."
---

# Playwright fixtures

For missing or nondeterministic records, begin with [test data](core/test-data.md) and [fixture scope and teardown](core/fixtures-hooks.md). Identify the smallest records the journey requires, which service owns them, how to verify readiness through its public contract, and how concurrent workers receive independent identities. Create records through the project-owned seed or test API. Retain a check against the real integration.

Use [project dependencies](core/projects-dependencies.md) or [global setup](core/global-setup.md) when the suite needs a common authenticated baseline. Read [page objects versus fixtures](architecture/pom-vs-fixtures.md) and [mock boundaries](architecture/when-to-mock.md) if test architecture is the problem. For intermittent failures, follow [flaky tests](debugging/flaky-tests.md). Compare a clean single run with concurrent runs starting from an empty state and inspect the first failure before accepting retries.

For a Playwright test that fails intermittently, differs in CI, or passes locally only sometimes, start with [Playwright debugging](debugging/playwright-debugging.md) (trace analysis, UI mode, state isolation) before changing the test.