---
name: agentation
description: "Capture human visual feedback on exact React UI elements with a development-only annotation toolbar. Use when the developer wants to point at rendered elements or share an annotated issue."
disable-model-invocation: true
---

# Agentation

Inspect the app's React version and existing toolbar mount. Use the repository's package manager to add `agentation@3.1.2` as a development dependency to a compatible React app when integration is requested. Add one client-side `<Agentation />` in the development-only app shell. With Vite use `import.meta.env.DEV`; in Next.js use `process.env.NODE_ENV === "development"`. Mount in a development component or use a development-only dynamic import if production builds omit devDependencies. Build production with the project's real install procedure to confirm the import resolves there.

For ordinary human annotations use the default copy mode: omit the endpoint prop. Start the app, activate **Start feedback mode**, select a real control, enter a comment, and copy the annotations. Verify both the comment and the selected element appear in the exported text. Confirm the toolbar is absent after a production build. Connecting an MCP server is a separate mode for explicitly requested live sync; see [upstream setup](upstream-setup.md) and verify the exact annotation reaches that server.
