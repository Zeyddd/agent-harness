---
name: devex-review
description: "Review developer experience (can a newcomer, or an agent, get running): exercise project onboarding, first useful output, debugging, configuration changes and recovery in a disposable checkout. The agent-onboarding variant is in references/agent-compatibility.md. Type-to-run only."
disable-model-invocation: true
---

Pick one real developer journey and success condition. Examples include a first local CMS-backed screen, swapping a request configuration, or tracing one user action through an API. Note host, dependency and cache state so another developer can reproduce the evidence.

Walk the published instructions from a clean disposable checkout. Capture elapsed time to the first successful result, undocumented commands, confusing defaults and breaks between services. Inspect the observable output itself, including seeded data. Separate waiting on downloads from setup and build time. Mark steps you could only inspect as inferred.

Exercise a recoverable local error relevant to that journey, such as a missing config in a fixture. Does the message name what failed, show a safe corrective action and identify the right logs? Try a documented routine edit and observe the test/restart loop. For libraries or tooling also sample interface discovery, examples and upgrade guidance.

Report findings in journey order, each with a concrete step, evidence, consequence and the smallest change that would help. Give the highest priority to reproducible blocks. Treat counts and timing as stronger evidence than subjective scores. Describe known environment constraints explicitly.

When the question is whether an agent can onboard the repository, boot its services, validate a small change and trust its docs, read [agent compatibility review](references/agent-compatibility.md).