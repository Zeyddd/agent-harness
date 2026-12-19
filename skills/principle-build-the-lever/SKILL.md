---
name: principle-build-the-lever
description: "Apply when work repeats (bulk edits, migrations, many similar checks) or when the proof must be rerun. Build the smallest tool that does or proves it (codemod, script, generator, or a skill your subagents follow) instead of working by hand. One-off work: just do it."
disable-model-invocation: true
---

# Build the Lever

When the work repeats, or the proof needs to be rerun, build the tool (a codemod, script, generator, or rerunnable check) instead of doing it by hand. The bar is repetition or rerunnable proof, not triviality. Otherwise just do it; leave no script behind.

- Do the first unit by hand, then build the tool and prove it by rerunning it on that unit. Make it safe to rerun.
- A deterministic tool beats fan-out. When you do fan out, write the recipe, the verification contract, and the fences as one skill the delegates read and cannot edit.
- Build the smallest script that does or proves the job, never a framework.
