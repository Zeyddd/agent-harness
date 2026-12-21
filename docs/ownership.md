# How the installer owns settings in other apps' files

The installer writes into files that other programs also edit: Claude Code's `settings.json`, T3's `settings.json`, Codex's `config.toml`, the user's git config, and the instruction files (`AGENTS.md`, T3 instruction files). For these **shared files** it owns only the individual values, array items and marked blocks it wrote, and it records exactly those as its ownership claims. It never rewrites anything else in a shared file. The rollback record `previous.changes` in `installation.json` is the one place a changed shared file's whole before and current contents are kept, so `restore` can undo the last install; the next install that records any change, including one that only releases ownership of a value you edited, replaces it, and an unchanged reinstall keeps the previous one. During an install and its recovery, `pending.json` in the state folder also holds the full before and current snapshots of every changed file until the install completes.

Files the harness creates for itself (skills, its release folder, `<instruction file's folder>/rules/agent-harness.md` for native Claude routes, the Claude plugin under `<state>/claude-plugins/`, and the Antigravity guard/MCP plugin under `<profile>/config/plugins/agent-harness/`) are still owned whole, as before. Native Claude routes write their policy directly to `<instruction file's folder>/rules/agent-harness.md` (loaded automatically by Claude Code as a user-level rule file) and write nothing to `CLAUDE.md`; an existing `CLAUDE.md` block from an older install is removed through the claims engine while leaving user text around it untouched. Dedicated T3 Claude instruction files (passed via `--append-system-prompt-file`) keep their inline marked block. Claude's hooks live inside the `agent-harness-tools` plugin (`hooks/hooks.json`), with `extraKnownMarketplaces` and `enabledPlugins` marked `required` when the guard hook is enabled; Antigravity's guard hook and MCP servers live inside `<profile>/config/plugins/agent-harness/` rather than shared `hooks.json` or `mcp_config.json`, skipping any server already defined in the shared `mcp_config.json` with a note.

## Claims

A claim is one thing the installer wrote in a shared file:

- **value**: a key path and the value written there, e.g. `["enabledPlugins", "agent-harness-tools@agent-harness-local"] = true` or `["defaultModelSelection"] = {...}` (whole object).
- **item**: an element the installer inserted into an array at a key path, e.g. a Claude `permissions.deny` rule.
- **block**: the text between a pair of `BEGIN`/`END` marker lines that the installer wrote (instruction files, Codex config, the include block in the user's git config).

## Record format

In `installation.json`, a shared file's entry under `owned` is:

```json
{
  "routes": ["mac-t3-defaults"],
  "format": "json",
  "claims": {
    "values": {"[\"defaultRuntimeMode\"]": "auto"},
    "items": {"[\"permissions\", \"deny\"]": ["Bash(git push --force*)"]},
    "blocks": {"# BEGIN agent-harness codex settings": "approval_policy = \"on-request\"\n"},
    "released": ["[\"defaultRuntimeMode\"]", "block:# BEGIN agent-harness codex settings"]
  }
}
```

- `format` is `json` (strict JSON and JSONC) or `text` (TOML and Markdown instruction files).
- Keys of `values` and `items` are `json.dumps(list_of_path_keys)`.
- `blocks` maps the `BEGIN` marker line to the exact body text between the markers.
- `released` lists claims the user took over (see below): values by their key as above, single array items as `item:<path key>:<json.dumps(item, sort_keys=True)>`, blocks as `block:<BEGIN marker>`.
- Claims hold no `before` or `current` snapshots. Whole-file snapshots of shared files exist only in the rollback record `previous.changes` (from the most recent install that recorded any change, ownership-only changes included) and, temporarily, in `pending.json` while an install or its recovery runs.

## Rules on every install

For each **value** the binding wants (`desired`), with `live` the current value in the file and `prior` the recorded claim:

| Situation | Action |
|---|---|
| Claimed, `live == prior` | Write `desired` (no change if equal); keep the claim with the new value. |
| Claimed, `live != prior` (changed or deleted by the user or the app) | Leave it. Move the key to `released`. Add a note. |
| Released | Leave it: it stays the user's for good, even if set back to the harness value, and even if the binding for it is briefly removed while the file stays bound. Add a note only if it differs from `desired`. |
| Not claimed, key missing | Add `desired` and claim it. |
| Not claimed, `live == desired` | Leave it; do not claim it (it was already the user's). |
| Not claimed, `live != desired` | Leave it. Add a note that it was not applied. |

Values the installer claimed before but no longer wants: if `live == prior`, remove the key; otherwise drop the claim silently. Empty parent objects are left in place.

**Items** follow the same idea per element: an item the installer inserted and still wants stays; one it no longer wants is removed if still present; one the user removed is released and not re-added (it stays the user's even if they add it back); new items are inserted at the end of the array. Items already present that the installer did not insert are never claimed or removed. Push-guard deny rules (from `merge_guard`) are the exception to releasing: a missing one is added back on every install with a note, and an identical rule already in the file is claimed so it keeps the guard's place, because a program can rewrite its settings file (Antigravity does on sign-in) and the guard must not silently disappear. Turn the guard off by removing `merge_guard` from `bindings.json`. Antigravity's `permissions.allow` and `permissions.ask` grants follow the same rule, because Antigravity rewrites that file on sign-in; change the route in `bindings.json` to drop one.

**Blocks**: if the block's body equals the recorded body, replace it with the new body (or remove the block when no longer wanted). If the body was edited, leave the block and release it, with a note. If a claimed block was deleted, release it and do not re-add it. A released block stays the user's, even if its text is restored. A block that exists with no claim and no release is a conflict (`BindingError`), because its ownership is unknown. Instruction blocks go at the end of the file; the Codex block goes at the very top of `config.toml` and contains only top-level keys and dotted keys, so it can never change the TOML table that following lines belong to.

Equality is exact JSON equality (`true` is not `1`). User values are never re-serialized: edits are made token by token, so formatting, numbers and escapes elsewhere in the file are kept byte for byte.

## Codex config

All installer content lives in one block at the top of `config.toml`:

```toml
# BEGIN agent-harness codex settings
approval_policy = "on-request"
plugins."agent-harness@agent-harness-t3".enabled = true
# END agent-harness codex settings
```

- A permission key is written only if the user's own text does not set it; if the user sets it to a different value, it is not written and a note says so.
- The plugin key is written only if the user's text has no setting for that plugin.
- After any change, including retirement, every setting outside the harness's own keys must parse to the same value at the same TOML path as before, and every harness key must be where it was written; otherwise the install stops. This catches a block placed under a user's table, marker text inside a TOML string, and invalid results.

## Notes

Every planned change can carry notes: plain sentences naming the file and the dotted key (or block) and what was not applied and why. The installer prints them after planning, with or without `--apply`.

## Races and recovery

Each shared-file change records the exact bytes it was planned from (or that the file was missing); if the file changed between planning and writing, the install stops and asks to run again. A file whose bytes would not change is not rewritten. A shared file is never deleted, and a missing one is not created when the harness has nothing to write in it. A record whose claims are all empty is the same as no record. Writes still go through the journal, so an interrupted install is recovered. `restore` is an explicit rollback: it returns every file changed by the last install to its exact earlier state, including removing a file that install created. Files whose bytes that install did not change are left alone, so later edits to them do not block the rollback.

## Retirement

When a route stops binding a shared file, the installer removes its unchanged claims from that file (values, items, blocks) and drops the record. A shared file is never deleted.

## Stable release path

Shared files never name a release folder. They name `<state>/active`, a link the installer owns that points at the installed release under `<state>/releases/<commit>`. A new release only moves that link, so after the first install the instruction blocks and T3 launch arguments stay byte-identical. An `active` path the harness did not create stops the install. The link belongs to every route. `restore` moves the link back with everything else, and pruning keeps the release the link and the last undo point at.
