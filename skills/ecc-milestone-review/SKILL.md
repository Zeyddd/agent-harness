---
name: ecc-milestone-review
description: "Use to judge an implementation, meaningful milestone or specific blocker against acceptance criteria and evidence. Design docs go to egm-review and test selection to test-strategy."
license: MIT
metadata:
  origin: "ECC; user-owned Codex adaptation"
  source-commit: "25278e7d7b6cf6e6a4e7a6c8e10f14ff22f0eb5b"
---

# Evidence-focused milestone review

Review the actual implementation against the user's required behavior. This skill defines review quality; it does not mandate a new agent, approve a merge, authorize external messages or turn a review-only request into edits.

## Establish scope

Identify the requested milestone, acceptance criteria and actual code state, including relevant uncommitted/untracked work. Use the correct base and head for the whole change; do not assume the last commit is the entire task. Read surrounding callers, contracts and tests where needed. Use a compact review package with evidence pointers rather than the whole conversation.

Check the ordinary user/runtime journey and required preservation/removal outcomes as well as the diff. A green suite does not establish requirements outside its exercised scope. For data products, check the requested meaning and filters, not merely that SQL executed or a chart rendered.

## Findings need evidence

For an actionable defect, provide:
- Exact location or missing requirement/boundary.
- Concrete input/state, triggering action and observed or reasoned bad outcome.
- Relevant caller/guard context and why existing checks do not address it.
- Severity based on user impact and the smallest appropriate correction.

Separate confirmed defects from plausible risks and unresolved evidence gaps. Do not assign artificial confidence percentages. A consequential uncertainty should remain visible as a targeted question/check, not disappear because proof is incomplete.

Zero findings is a valid result. Consolidate duplicates. Avoid speculative features, stylistic preferences, arbitrary file/function limits and blanket rewrites. Large code is not itself proof of poor architecture; demonstrate coupling, duplication, unnecessary responsibility or a maintenance consequence. Preserve domain capabilities.

## Resolve without review loops

Existing same-state test evidence may be inspected; rerun only checks that are missing or invalidated. Do not repeat the same suite or dispatch another reviewer just to confirm another agent's agreement.

Review at a meaningful milestone or specific blocker. Re-review only affected changes or unresolved consequential concerns that require new judgment. Optional improvements do not silently expand acceptance scope. Never stop with a known required defect described as complete merely to satisfy a review-round limit.

Return the verdict, actionable findings, requirement/evidence gaps and limitations. Label author self-review honestly; do not call it independent. A code review verdict is not proof that an untested live integration works.

## Attribution

User-owned Codex adaptation of ECC's `agents/code-reviewer.md` agent prompt by Affaan Mustafa, pinned at [25278e7d7b6cf6e6a4e7a6c8e10f14ff22f0eb5b](https://github.com/affaan-m/ECC/tree/25278e7d7b6cf6e6a4e7a6c8e10f14ff22f0eb5b). See [ECC-LICENSE.txt](ECC-LICENSE.txt). The upstream all-changes review mandate, numeric confidence cutoff, generic style thresholds and Claude model/tool bindings are intentionally not carried over.
