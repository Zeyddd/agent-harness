---
name: improve-codebase-architecture
description: "Architecture friction diagnosis in one change area: traces a recent change or named module through the files and interfaces it touches, finds shallow modules and leaky seams, and proposes deepening refactors with before/after diagrams. Use when a change spans too many modules or is hard to test."
---

Read [the architecture walkthrough](references/review.md) and [module design vocabulary](references/design/GUIDE.md). Start with one recent change and trace the files and interfaces a developer must understand to make it. Compare candidate simplifications against the current path and explain which complexity actually disappears. Use project language and the requested output format. Consult an independent reviewer when appropriate using the current provider's available review facilities.
