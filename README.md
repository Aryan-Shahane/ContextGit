# ContextGit

**Git for AI context:** branch, experiment in parallel, and merge what works across independent Claude Code sessions.

ContextGit stores portable, user-approved context snapshots (structured entries + Markdown files) in a shared, version-controlled backend. Each person keeps their own Claude Code account; a local MCP bridge, a SessionStart hook and plugin skills connect their sessions to the shared context. It is *not* a code VCS, a chat, or an API wrapper, and it does not recreate a Claude conversation, hidden reasoning or model memory.

## Quick start
```bash
python -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
python scripts/demo.py            # both scenarios, isolated temp data
pytest -q                         # test suite
```
Real use:
```bash
contextgit serve --db contextgit.db                 # 127.0.0.1:8000, dashboard at /login
contextgit admin create-user alice --db contextgit.db   # prints a token once
contextgit login --server http://127.0.0.1:8000 --profile alice
contextgit workspace create hackathon --from-dir examples/hackathon/initial
contextgit invite hackathon --role editor           # Bob: contextgit join CODE
contextgit branch backend-experiment --from main -w hackathon
contextgit start --workspace hackathon --branch backend-experiment
contextgit drafts list && contextgit commit DRAFT_ID -m 'Record findings'
contextgit diff main backend-experiment && contextgit log backend-experiment
contextgit mr open --source backend-experiment --target main
contextgit mr show MR_ID; contextgit mr resolve MR_ID --key architecture.database --take-source
contextgit mr merge MR_ID                           # owner only for main
```
Use `contextgit --help` for every command. Two users on one machine: `--profile alice` / `--profile bob` (or `CONTEXTGIT_PROFILE`).

## Resume scenario
`python scripts/demo.py` runs it (Scenario B). Manually: create a workspace from `examples/resume/initial`, branch `tesla-backend` and `nvidia-ai`, add tailored files there, then `contextgit mr open`, deselect job-specific items with `contextgit mr select MR_ID --key emphasis.tesla-backend --deselect` (and `--file` for files), and merge.

## Node view
The dashboard has a full-screen, read-only node graph at `/ui/<workspace>/graph` (commits, branches, handoffs, merge requests; pan/zoom, filters, table fallback). Not yet checked in a real browser.

## Multiple models
See [docs/multi-agent.md](docs/multi-agent.md): per-agent branches, fan-out/fan-in via review, and opt-in autonomous handoffs.

## Claude Code
See [docs/claude-setup.md](docs/claude-setup.md). Architecture: [docs/architecture.md](docs/architecture.md). Demo: [docs/demo.md](docs/demo.md).

## Security notes
- Binds to 127.0.0.1 by default. For remote users use a trusted private network or an HTTPS reverse proxy; never expose raw HTTP with credentials. The dashboard marks cookies `Secure` unless `--insecure-cookies` is passed (loopback testing only).
- Tokens are shown once, stored only as SHA-256 digests; client profiles are 0600 files. Dashboard sessions are hashed, expire after 8 h, are HttpOnly/SameSite and use CSRF tokens.
- Context is untrusted data; always review diffs before committing. Staging via MCP never publishes.

## Known limitations
- Portable context only: not Claude's internal state. An already-running session keeps old context; pulling only adds newer context.
- Merges are key-based and deterministic, not semantic. Duplicate detection is an advisory token-overlap heuristic. Markdown files merge at file level.
- Partial merges: excluded changes stay on the source branch but later three-way merges may treat them as already merged; re-propose them in a new commit.
- SQLite single-node only (PostgreSQL untested). The schema is created with `create_all` at startup; **Alembic migrations are not wired up yet**, so schema changes need a manual migration.
- Not exercised live: a real Claude Code model session and a cross-device run. `claude plugin validate` and `claude mcp add/list` were run against Claude Code 2.1.332.
- Multi-agent fan-out and autonomous handoffs are tested with a fake agent only, not real Codex/Gemini. New columns/tables need a fresh database (no migrations yet).
- Requires the `mcp` 1.x SDK (`mcp<2`); the 2.x line renamed FastMCP.
