---
name: status
description: Show the ContextGit workspace, bound branch, loaded revision and remote head for this session.
---

Call the `context_status` MCP tool (server `contextgit`) and report: workspace, branch, loaded commit, remote head, and whether the session is stale. If stale, explain that `/contextgit:pull` adds newer context but cannot remove older context already in this conversation; for a clean state the user should start a new session with `contextgit start`.
