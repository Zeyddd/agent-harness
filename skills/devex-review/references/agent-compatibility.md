Absorbed from the `check-agent-compatibility` skill. Use it when the question is how easily an agent can onboard and validate the repository.

# Agent compatibility review

In an isolated working copy, trace four independently verifiable questions:

1. **Repository inventory.** Locate the entry instructions, toolchain versions, lockfiles, example environment, service dependencies and test entry point. Record conflicting directions with file locations. If the project uses a known compatibility scanner, record its raw output as a secondary signal.
2. **Cold startup.** Starting at the documented entry point, reproduce the shortest path to the intended service or UI. Record time to ready, where it asks for credentials, and the first concrete failure. Avoid colliding with an existing stack. Treat Docker, databases and other ordinary local prerequisites as friction, not failure, and do not infer a failure from a lockfile or a bound port alone.
3. **Validation loop.** Follow one plausible small edit from source to a targeted check. Capture the command, duration and observable output. Distinguish incremental from cold costs.
4. **Docs reliability.** Cross-check claimed URLs, ports, scripts and prerequisites against package/config declarations and observed behavior. Name missing state or sample data.

Report the highest-cost mismatch first with actual command, symptom, expected result and minimal fix. Mark untested boundaries. Split the questions across separate workers only when repository size, available capacity and their independence warrant it.

The upstream per-question review prompts ([startup](agent-compatibility/agents/startup-review.md), [validation](agent-compatibility/agents/validation-review.md), [docs reliability](agent-compatibility/agents/docs-reliability-review.md), [scanner](agent-compatibility/agents/compatibility-scan-review.md)) give more detail. Their numeric scores are optional, and their unpinned `npx agent-compatibility@latest` scanner downloads and runs a package, so use it only when the user approves.
