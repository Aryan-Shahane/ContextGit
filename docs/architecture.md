# Architecture

```
Claude Code (user A) --stdio--> contextgit mcp ---\
Claude Code (user B) --stdio--> contextgit mcp ----+--HTTP + bearer--> FastAPI server --> SQLite (WAL)
contextgit CLI / SessionStart hook --------------/        \-> Jinja2 dashboard (session cookie + CSRF)
```

- **Server is authoritative.** `service.py` enforces membership/roles on every call; the actor always comes from the bearer token or dashboard session, never from request JSON. Non-members get 404 so workspace and commit IDs do not leak.
- **Data model.** Full snapshots per commit (canonical JSON, SHA-256 `snapshot_hash`, timestamps excluded). Branches are pointers. Merge commits have two parents. Commits are never updated.
- **Concurrency.** SQLite WAL, `BEGIN IMMEDIATE` write transactions, and compare-and-swap branch updates (`UPDATE ... WHERE head = expected`). Stale writers get 409.
- **Merge.** `merge.py` is pure: merge-base over both parent links (ambiguous criss-cross bases are rejected), then per-key / per-file three-way comparison with a MISSING sentinel. Files merge at file level. A merge request pins source head, target head and base; a moved branch makes it stale (409). The merged snapshot is the reviewed result, not a union.
- **Protected main.** Only merge requests advance `main`, and only owners may merge into it.
- **Agent boundary.** The MCP bridge exposes read, branch, *local* stage and open-MR tools only. Commit, invite and merge approval live in the human CLI/dashboard. Staged drafts are local files (0600) scoped by profile.
- **Context is untrusted data.** Injected context is wrapped in a delimited block with an explicit untrusted-data notice. This reduces, but cannot eliminate, prompt-injection risk; user review of diffs is the main control.
