"""Adapters for agent CLIs (Claude Code, OpenAI Codex CLI, Gemini CLI).

Pure command/config builders: nothing here executes a CLI or edits any agent's config.
Flags used are only those documented by each vendor; items that could not be verified are marked.
"""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass

AGENT_NAMES = ("claude", "codex", "gemini")
# Non-secret identifiers passed to the MCP bridge / hook. Tokens are never forwarded.
FORWARD_ENV = ("CONTEXTGIT_WORKSPACE", "CONTEXTGIT_WORKSPACE_NAME", "CONTEXTGIT_BRANCH",
               "CONTEXTGIT_PROFILE", "CONTEXTGIT_LOADED_COMMIT", "CONTEXTGIT_HOME")


@dataclass(frozen=True)
class Agent:
    name: str
    exe: str
    startup_context: str  # how context reaches the model at session start


AGENTS = {
    "claude": Agent("claude", "claude", "SessionStart hook (plugin or settings.json)"),
    "codex": Agent("codex", "codex", "MCP get_context tool (no SessionStart hook verified)"),
    "gemini": Agent("gemini", "gemini", "MCP get_context tool (no SessionStart hook verified)"),
}


def get(name: str) -> Agent:
    if name not in AGENTS:
        raise ValueError(f"unknown agent {name!r}; choose from {', '.join(AGENT_NAMES)}")
    return AGENTS[name]


def installed(name: str) -> str | None:
    return shutil.which(get(name).exe)


def register_command(name: str, contextgit_exe: str) -> list[str]:
    """argv that registers the stdio MCP bridge with that agent (run by the user)."""
    get(name)
    if name == "claude":
        return ["claude", "mcp", "add", "--transport", "stdio", "--scope", "local", "contextgit", "--",
                contextgit_exe, "mcp"]
    if name == "codex":
        return ["codex", "mcp", "add", "contextgit", "--", contextgit_exe, "mcp"]
    return ["gemini", "mcp", "add", "contextgit", contextgit_exe, "mcp"]


def config_snippet(name: str, contextgit_exe: str) -> str:
    """Config text that forwards the non-secret session variables to the MCP bridge."""
    get(name)
    if name == "codex":  # ~/.codex/config.toml; env_vars forwards listed variables
        vars_ = ", ".join(f'"{v}"' for v in FORWARD_ENV)
        return f'[mcp_servers.contextgit]\ncommand = "{contextgit_exe}"\nargs = ["mcp"]\nenv_vars = [{vars_}]\n'
    if name == "gemini":  # .gemini/settings.json; $VAR substitution in env
        env = {v: f"${v}" for v in FORWARD_ENV}
        return json.dumps({"mcpServers": {"contextgit": {"command": contextgit_exe, "args": ["mcp"],
                                                        "env": env, "trust": False}}}, indent=2) + "\n"
    return json.dumps({"mcpServers": {"contextgit": {"type": "stdio", "command": contextgit_exe,
                                                    "args": ["mcp"]}}}, indent=2) + "\n"


def interactive_command(name: str) -> list[str]:
    """New interactive session. Never resumes or continues a previous one."""
    return [get(name).exe]


def headless_command(name: str, prompt: str, *, allow_writes: bool = False) -> list[str]:
    """One-shot non-interactive run using the user's own logged-in CLI.

    Read-only by default. allow_writes only widens the Codex sandbox; Claude and Gemini keep their own
    permission prompts/denials (we never pass bypass or auto-approve flags).
    """
    get(name)
    if name == "claude":
        return ["claude", "-p", prompt]
    if name == "codex":
        return ["codex", "exec", "--sandbox", "workspace-write" if allow_writes else "read-only", prompt]
    return ["gemini", "-p", prompt]


def session_env(workspace_id: str, workspace_name: str, branch: str, profile: str, commit: str) -> dict:
    return {"CONTEXTGIT_WORKSPACE": workspace_id, "CONTEXTGIT_WORKSPACE_NAME": workspace_name,
            "CONTEXTGIT_BRANCH": branch, "CONTEXTGIT_PROFILE": profile, "CONTEXTGIT_LOADED_COMMIT": commit}
