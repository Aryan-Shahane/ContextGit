import json

import pytest
from typer.testing import CliRunner

from contextgit import agents as ag
from contextgit.cli import app


def test_register_commands_match_vendor_syntax():
    assert ag.register_command("claude", "/x/cg") == ["claude", "mcp", "add", "--transport", "stdio", "--scope", "local", "contextgit", "--", "/x/cg", "mcp"]
    assert ag.register_command("codex", "/x/cg") == ["codex", "mcp", "add", "contextgit", "--", "/x/cg", "mcp"]
    assert ag.register_command("gemini", "/x/cg") == ["gemini", "mcp", "add", "contextgit", "/x/cg", "mcp"]


def test_headless_commands_never_bypass_permissions():
    for a in ag.AGENT_NAMES:
        for w in (False, True):
            argv = ag.headless_command(a, "do it", allow_writes=w)
            assert argv[-1] == "do it" and not any("yolo" in x or "dangerously" in x or "full-access" in x or "full-auto" in x for x in argv)
    assert "read-only" in ag.headless_command("codex", "p")
    assert "workspace-write" in ag.headless_command("codex", "p", allow_writes=True)
    assert ag.headless_command("gemini", "p")[:2] == ["gemini", "-p"]


def test_snippets_forward_ids_but_no_secrets():
    toml = ag.config_snippet("codex", "/x/cg")
    assert "[mcp_servers.contextgit]" in toml and "CONTEXTGIT_BRANCH" in toml
    g = json.loads(ag.config_snippet("gemini", "/x/cg"))["mcpServers"]["contextgit"]
    assert g["env"]["CONTEXTGIT_BRANCH"] == "$CONTEXTGIT_BRANCH" and g["trust"] is False
    for a in ag.AGENT_NAMES:
        assert "TOKEN" not in ag.config_snippet(a, "/x/cg").upper().replace("CONTEXTGIT", "")


def test_unknown_agent_and_cli():
    with pytest.raises(ValueError):
        ag.get("gpt")
    r = CliRunner().invoke(app, ["agents", "setup", "codex"])
    assert r.exit_code == 0 and "codex mcp add contextgit" in r.output
    assert CliRunner().invoke(app, ["agents", "setup", "nope"]).exit_code != 0
    assert CliRunner().invoke(app, ["agents", "list"]).exit_code == 0


def test_start_agent_dry_run(server, tmp_path, monkeypatch):
    from contextgit.client import Client, save_profile
    monkeypatch.setenv("CONTEXTGIT_HOME", str(tmp_path / "cfg"))
    monkeypatch.chdir(tmp_path)
    tok = server.user("alice")
    save_profile("alice", server.url, tok)
    Client(server.url, tok).create_workspace("w", None)
    r = CliRunner().invoke(app, ["start", "-w", "w", "-b", "main", "-a", "codex", "--dry-run", "-p", "alice"])
    assert r.exit_code == 0 and "agent=codex" in r.output
    r = CliRunner().invoke(app, ["start", "-w", "w", "-b", "main", "-a", "bogus", "--dry-run", "-p", "alice"])
    assert r.exit_code != 0
