---
name: merge-request
description: Open a ContextGit merge request after the user explicitly asks.
argument-hint: <target-branch>
disable-model-invocation: true
---

Only proceed because the user invoked this command. Call `open_merge_request` with the bound branch as source and `$ARGUMENTS` (default `main`) as target. Show conflicts and non-conflicting changes, and any advisory duplicate warnings (heuristic only).

Tell the user that review and the final merge happen outside Claude: `contextgit mr show MR_ID`, `contextgit mr resolve ...`, and an owner runs `contextgit mr merge MR_ID` (or uses the dashboard). Remind them that partially merged history can hide excluded changes from later merges.
