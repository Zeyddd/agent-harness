---
name: architect
description: "Sketch types, signatures, and module structure before code, then stay in the loop while implementation fills in. Use for /architect, 'architect this', 'design this', or non-trivial work where jumping to code would lock in the wrong shape."
disable-model-invocation: true
---

# Architect

Before writing code, trace every system the change touches, then sketch its shape (types, signatures, module boundaries) so that each piece of state has one owner, each task has one way to do it, and callers need to know least. Redesign instead of patching if workarounds repeat.

When the user asked for or agreed to a comparison, sketch two different shapes and pick the better one; for a large or contested design, run the **arena** skill instead of sketching alone.
