---
name: principle-never-block-on-the-human
description: "Apply when deciding whether to ask the human or keep going: ask only what the human alone can know, never what you can work out yourself."
disable-model-invocation: true
---

# Block Only on What the Human Alone Can Know

The human supervises asynchronously. Block on what only they can know; never block on what you can work out.

- Ask about intent: what they want, what success looks like, the bar or acceptance criteria, product and taste choices. Ask at most three questions at a time, with a recommended answer.
- Work out everything else yourself: starting a service, finding a command, reading code, trying approaches. Keep trying; come to the human only after real attempts, saying what you tried.
- Proceed, then present. Do the work, show the result, explain why.
- Irreversible actions (force-push, delete production data, send external messages) still require confirmation.
