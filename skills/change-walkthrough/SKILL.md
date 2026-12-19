---
name: change-walkthrough
description: "Explain one code change or user flow so the user can understand and review it. Use when explicitly invoked for a learning walkthrough; do not turn ordinary implementation into a lesson. It teaches a change and does not judge it; to review one use ecc-milestone-review."
disable-model-invocation: true
---

# Change walkthrough

Help the user understand one concrete change well enough to judge its behavior. Read the relevant request, diff, callers and tests first. If no change is specified, use the active task when unambiguous; otherwise ask which change to inspect.

Start with a user action and its expected result. Trace only the relevant path through the code, identifying where data or state changes and the rule that must remain true. Explain unfamiliar terms when they first matter, using the actual code as the example.

Show the important changed functions and why they changed. Include one plausible failure case and explain how the relevant check would detect it. Distinguish a proposed test from one actually run, and local or simulated evidence from real integration evidence. Do not run services or modify code merely to provide a walkthrough.

Keep the first explanation short. Link exact code locations and offer deeper detail only where useful. Avoid large inventories, internal coordination labels and an unrelated architecture tour.

Invite the user to explain one consequential point in their own words, such as what must happen if the request fails or why the changed condition is needed. Use their answer to correct misunderstandings with code evidence. Do not make a quiz or a reply a prerequisite for completing an already-authorized task.

This skill explains existing or proposed work. It does not authorize edits, new dependencies, broader review or changes to the accepted scope.
