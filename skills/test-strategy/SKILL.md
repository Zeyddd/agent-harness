---
name: test-strategy
description: "Use to pick the smallest useful checks for a change or bug fix based on failure risk and existing tests. For a milestone verdict use ecc-milestone-review."
---

# Choose checks that establish the result

## Inputs

Use the requested behavior, changed code/contracts, known failure, existing tests and mandatory project gates. Include relevant environment limits and any earlier results whose revision and assumptions still apply.

## Procedure

1. State the behavior that must remain true and how the current change could violate it. Identify an observable oracle: a returned value, persisted state, rejected action, user interaction or measured bound. Avoid asserting the implementation's internal arrangement unless that arrangement is itself the required contract.
2. Find the closest existing check. Extend it when the intended failure fits its purpose. Do not introduce another framework, suite or helper layer to restate an already-covered behavior.
3. Choose the necessary boundary. A pure calculation usually belongs in a unit test. Serialization and client compatibility need contract checks. Transactions, authorization and dependency behavior may need integration checks. A browser journey is appropriate when navigation, focus or rendered interaction matters. Property tests suit a meaningful invariant across varied inputs; load checks need an evidenced capacity question.
4. For a defect, use a case that distinguishes the faulty behavior from the correction when practical. For a small reversible presentation or configuration edit, an existing check or direct inspection can be sufficient. Do not manufacture a failing command merely to satisfy a ritual.
5. Keep inputs and state controlled. Use isolated test data, a reproducible clock or seed where useful, and cleanup tied to test ownership. Mock a dependency boundary when its contract is the subject; do not mock away the behavior being verified. Preserve first-failure evidence instead of masking flakes with added retries.
6. Run the selected checks in the actual project environment. Broaden only when a changed shared dependency, failed check or uncovered requirement creates a concrete remaining risk. Reuse results when their code, dependency and environment assumptions remain valid.

## Output

Record each material requirement with its check, result and limitation in the existing task record. Separate “not exercised” from “failed.” pstack's principle-prove-it-works owns how those observations support completion claims; ecc-milestone-review owns independent implementation review.

Use playwright-fixtures (data, setup and Playwright flakiness), property-based-testing or ci-test-reliability (suite behavior under concurrency) for the selected technique. This guide chooses coverage; it does not require every technique or add a universal end-to-end gate.

## Primary references

- [pytest integration practices](https://docs.pytest.org/en/stable/explanation/goodpractices.html).
- [Playwright behavior-focused and isolated tests](https://playwright.dev/docs/best-practices).
- [Hypothesis generated inputs and properties](https://hypothesis.readthedocs.io/en/latest/quickstart.html).
