# Claude Code setup

Verified against Claude Code 2.1.332 (`claude plugin validate` passes; `claude mcp add` + `claude mcp list` report the server Connected). A full live model session has **not** been exercised by the build (see docs/demo.md for the manual smoke test).

## 1. Register the MCP server (works without the plugin)
```bash
claude mcp add --transport stdio --scope local contextgit -- "$(command -v contextgit)" mcp
claude mcp list        # contextgit should show Connected;  /mcp inside Claude shows its tools
```
`.mcp.json.example` is the project-scoped equivalent (no secrets; credentials come from your `contextgit login` profile).

## 2. Load the plugin (skills + SessionStart hook)
```bash
claude --plugin-dir /absolute/path/to/plugin/contextgit
```
Skills: `/contextgit:status`, `:branch NAME`, `:pull`, `:commit`, `:diff REF`, `:merge-request TARGET`.
The plugin deliberately does **not** bundle an MCP server, so step 1 never creates a duplicate.

### Alternative: project-local hook (do NOT combine with the plugin hook)
Copy `examples/settings-hook/settings.json.example` into `.claude/settings.json`. Using both duplicates injected context.

## 3. Start sessions
```bash
contextgit start --workspace hackathon --branch backend-experiment   # new interactive session, no --resume
```
The launcher passes workspace/branch/profile/loaded-commit through environment variables, so two concurrent sessions in one repo cannot change each other's branch. `contextgit use W B` writes a gitignored `.contextgit/binding.json` default (explicit options win).

## Notes and limits
- Claude Code inlines at most ~10,000 characters of hook `additionalContext`; the hook defaults to 9,500 (`CONTEXTGIT_HOOK_BUDGET`). Larger context is listed in an omitted manifest and available via `get_context`.
- On `resume`/`compact` the hook only reports binding and staleness; it never re-injects or rewrites history.
- `/contextgit:pull` adds newer context but cannot remove older context from a running session. Start a fresh session for a clean state.
- Claude's own permissions still apply: a model with shell access could try to run `contextgit commit`; that command asks for interactive confirmation and shows the diff, so keep Bash approvals for it on "ask".
- ContextGit never touches Claude credentials, transcripts or global config.

## Other agents (Codex CLI, Gemini CLI)
`contextgit agents list` shows what is installed; `contextgit agents setup codex|gemini|claude` prints the registration command, and `--snippet` prints config that forwards the non-secret session variables (`CONTEXTGIT_WORKSPACE`, `CONTEXTGIT_BRANCH`, ...). Nothing is executed or written for you.
`contextgit start --agent codex|gemini` launches a fresh session with those variables set. Codex and Gemini have no SessionStart hook wired up here, so ask the agent to call the `get_context` MCP tool first. **Not verified against real Codex/Gemini installs** (not available in the build sandbox); the command shapes come from vendor docs and are unit-tested only.
