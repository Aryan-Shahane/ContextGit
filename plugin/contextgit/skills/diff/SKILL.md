---
name: diff
description: Compare the active ContextGit branch with another ref.
argument-hint: <ref, e.g. main>
---

Call `diff_context` from `$ARGUMENTS` to the bound branch (get the branch from `context_status`). Present added / deleted / modified entries with before and after values, and a summary of file changes. Note provenance-only changes separately.
