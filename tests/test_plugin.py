import json
import os
import re
from pathlib import Path

P = Path(__file__).resolve().parent.parent / "plugin" / "contextgit"
SKILLS = {"status", "branch", "pull", "commit", "diff", "merge-request"}


def test_manifest_and_hook_config():
    assert json.loads((P / ".claude-plugin/plugin.json").read_text())["name"] == "contextgit"
    h = json.loads((P / "hooks/hooks.json").read_text())["hooks"]["SessionStart"]
    cmd = h[0]["hooks"][0]
    assert "${CLAUDE_PLUGIN_ROOT}" in cmd["command"] and cmd["timeout"] <= 10
    assert os.access(P / "scripts/session-start.sh", os.X_OK)
    assert not (P / ".mcp.json").exists()  # no duplicate MCP registration with the documented setup


def test_skills_frontmatter_and_safety():
    assert {d.name for d in (P / "skills").iterdir()} == SKILLS
    for name in SKILLS:
        t = (P / "skills" / name / "SKILL.md").read_text()
        fm = re.match(r"---\n(.*?)\n---\n", t, re.DOTALL).group(1)
        assert f"name: {name}" in fm and "description:" in fm
        if name in {"branch", "pull", "commit", "merge-request"}:
            assert "disable-model-invocation: true" in fm
    c = (P / "skills/commit/SKILL.md").read_text()
    assert "never attempt to run `contextgit commit`" in c and "hypothes" in c
