"""SessionStart hook: inject a bounded context bundle. Only the hook JSON goes to stdout."""
from __future__ import annotations

import json
import os
import sys

from .client import ApiError, Client
from .render import render_context

# Claude Code caps additionalContext at 10,000 chars inline; stay under it by default.
DEFAULT_BUDGET = int(os.environ.get("CONTEXTGIT_HOOK_BUDGET", 9500))


def _out(text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}


def build(event: dict, env: dict | None = None) -> dict:
    env = os.environ if env is None else env
    ws, br = env.get("CONTEXTGIT_WORKSPACE"), env.get("CONTEXTGIT_BRANCH")
    cwd = event.get("cwd") or os.getcwd()
    if not (ws and br):
        try:
            with open(os.path.join(cwd, ".contextgit", "binding.json")) as f:
                b = json.load(f)
            ws, br = b["workspace"], b["branch"]
        except (OSError, ValueError, KeyError):
            return _out("ContextGit: no workspace/branch configured for this session, so no shared context was loaded. "
                        "Start with `contextgit start --workspace W --branch B` or run `contextgit use W B`.")
    source = event.get("source", "startup")
    try:
        client = Client.from_profile(env.get("CONTEXTGIT_PROFILE"), timeout=3.0)
        commit = client.context(ws, br)["commit"]
    except ApiError as e:
        return _out(f"ContextGit: could not load context for {br} ({e.detail}). No shared context is loaded; "
                    "do not assume any. Retry later with the contextgit MCP tools.")
    loaded = env.get("CONTEXTGIT_LOADED_COMMIT")
    if source in ("resume", "compact") and loaded:
        state = "up to date" if loaded == commit["id"] else f"STALE (remote head {commit['id']})"
        return _out(f"ContextGit: this session is bound to branch {br} (loaded commit {loaded}, {state}). "
                    "Use the get_context tool to pull newer context; earlier context in this conversation "
                    "cannot be removed.")
    return _out(render_context(env.get("CONTEXTGIT_WORKSPACE_NAME") or ws, br, commit, DEFAULT_BUDGET))


def main() -> None:
    try:
        event = json.load(sys.stdin)
    except Exception:
        event = {}
    try:
        payload = build(event)
    except Exception as e:  # never break session startup
        payload = _out(f"ContextGit: hook failed ({type(e).__name__}); no shared context loaded.")
    sys.stdout.write(json.dumps(payload))


if __name__ == "__main__":
    main()
