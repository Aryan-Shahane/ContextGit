---
name: branch
description: Create a ContextGit experiment branch and give the command to start a clean session on it.
argument-hint: <new-branch-name>
disable-model-invocation: true
---

Create the branch `$ARGUMENTS` from the explicit ref `main` (or the ref the user names) with the `create_branch` MCP tool.

Then tell the user, exactly: this running session is NOT switched and its history is NOT reset. To work on the new branch, run in a shell:

`contextgit start --workspace <workspace> --branch $ARGUMENTS`
