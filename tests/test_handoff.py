import sys
import textwrap

import pytest
from typer.testing import CliRunner

from contextgit import drafts as dr
from contextgit import runner
from contextgit.cli import app
from contextgit.client import ApiError, Client, save_profile

R = CliRunner()


def E(v, status="proposed"):
    return {"kind": "experiment", "title": v, "value": v, "status": status, "provenance": {"source": "agent"}}


@pytest.fixture()
def env(server, tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXTGIT_HOME", str(tmp_path / "cfg"))
    monkeypatch.chdir(tmp_path)
    toks = {h: server.user(h) for h in ("alice", "bob")}
    for h, t in toks.items():
        save_profile(h, server.url, t)
    a, b = Client(server.url, toks["alice"]), Client(server.url, toks["bob"])
    a.create_workspace("w", {"entries": {"project.goal": {"kind": "fact", "title": "g", "value": "x", "status": "accepted", "provenance": {}}}, "files": {}})
    b.redeem(a.invite("w", "editor"))
    return server, a, b


def test_guardrails_server_side(env):
    server, a, b = env
    # agent-requested handoff is pending while autonomy is off
    h = a.create_handoff("w", from_agent="claude", to_agent="codex", prompt="try X", task_id="t1")
    assert h["status"] == "pending" and h["depth"] == 1
    with pytest.raises(ApiError) as e:
        a.report_handoff("w", h["id"], "running")  # cannot run unapproved
    assert e.value.status == 409
    # only owner can flip autonomy; a stranger/editor cannot
    with pytest.raises(ApiError) as e:
        b.set_autonomy("w", True)
    assert e.value.status == 403
    a.set_autonomy("w", True)
    h2 = a.create_handoff("w", from_agent="claude", to_agent="gemini", prompt="try Y", task_id="t1")
    assert h2["status"] == "approved"
    # depth cap: child of depth-1 is depth 2 (ok), grandchild refused
    c = a.create_handoff("w", from_agent="codex", to_agent="gemini", prompt="sub", task_id="t1", parent_id=h2["id"])
    assert c["depth"] == 2
    with pytest.raises(ApiError) as e:
        a.create_handoff("w", from_agent="gemini", to_agent="claude", prompt="deeper", task_id="t1", parent_id=c["id"])
    assert e.value.status == 409
    # per-task cap
    with pytest.raises(ApiError):
        for _ in range(6):
            a.create_handoff("w", from_agent="claude", to_agent="codex", prompt="p", task_id="t1")
    # bad agent / oversize prompt / invalid task id
    for bad in ({"to_agent": "gpt"}, {"prompt": "x" * 9000}, {"task_id": "../x"}):
        body = dict(from_agent="claude", to_agent="codex", prompt="p", task_id="t9") | bad
        with pytest.raises(ApiError) as e:
            a.create_handoff("w", **body)
        assert e.value.status == 400
    # only requester or owner decides; bob cannot run alice's handoff
    with pytest.raises(ApiError) as e:
        b.report_handoff("w", h2["id"], "running")
    assert e.value.status in (403, 404)


def test_handoff_branches_pin_base_and_main_untouched(env):
    server, a, b = env
    main = next(x["head"] for x in a.branches("w") if x["name"] == "main")
    h = a.create_handoff("w", from_agent="human", to_agent="codex", prompt="p", task_id="t2", human_initiated=True)
    assert h["base_commit"] == main and h["status"] == "approved"
    br = {x["name"]: x["head"] for x in a.branches("w")}
    assert br[h["branch"]] == main and br["main"] == main


def test_runner_end_to_end_with_fake_agent(env, tmp_path):
    server, a, b = env
    h = a.create_handoff("w", from_agent="human", to_agent="codex", prompt="p", task_id="t3", human_initiated=True)
    fake = tmp_path / "fake_agent.py"
    fake.write_text(textwrap.dedent('''
        import os
        from contextgit import drafts as dr
        from contextgit.client import Client
        c = Client.from_profile(os.environ["CONTEXTGIT_PROFILE"])
        wid, br, head = os.environ["CONTEXTGIT_WORKSPACE"], os.environ["CONTEXTGIT_BRANCH"], os.environ["CONTEXTGIT_LOADED_COMMIT"]
        assert os.environ["CONTEXTGIT_HANDOFF_ID"] and os.environ["CONTEXTGIT_AGENT"] == "codex"
        dr.stage(os.environ["CONTEXTGIT_PROFILE"], wid, "w", br, head, {"upsert_entries": {"finding.codex": {"kind": "experiment", "title": "t", "value": "v", "status": "proposed", "provenance": {"source": "codex"}}}})
    '''))
    code = runner.run_handoff(a, server_ws := a.workspace("w")["id"], "w", h, "alice", argv_override=[sys.executable, str(fake)])
    assert code == 0 and server_ws
    assert next(x for x in a.handoffs("w") if x["id"] == h["id"])["status"] == "done"
    # agent output was only STAGED locally; branch and main unchanged until a human commits
    drafts = [d for d in dr.list_drafts("alice") if d["branch"] == h["branch"]]
    assert len(drafts) == 1 and not drafts[0]["published"]
    assert "finding.codex" not in a.context("w", h["branch"])["commit"]["snapshot"]["entries"]
    r = R.invoke(app, ["fanout", "commit", "t3", "--yes", "-w", "w", "--profile", "alice"])
    assert r.exit_code == 0 and "committed" in r.output
    assert "finding.codex" in a.context("w", h["branch"])["commit"]["snapshot"]["entries"]
    assert "finding.codex" not in a.context("w", "main")["commit"]["snapshot"]["entries"]


def test_unapproved_runner_refused_and_cli(env):
    server, a, b = env
    h = a.create_handoff("w", from_agent="claude", to_agent="gemini", prompt="p", task_id="t4")
    with pytest.raises(PermissionError):
        runner.run_handoff(a, "x", "w", h, "alice", argv_override=["true"])
    r = R.invoke(app, ["handoff", "approve", h["id"], "-w", "w", "--profile", "alice"])
    assert r.exit_code == 0 and "approved" in r.output
    r = R.invoke(app, ["autonomy", "on", "-w", "w", "--profile", "bob"])
    assert r.exit_code != 0
    assert R.invoke(app, ["autonomy", "on", "-w", "w", "--profile", "alice"]).exit_code == 0


async def test_mcp_request_handoff_pending_without_autonomy(env):
    import json as _j
    import os

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    server, a, b = env
    wid = a.workspace("w")["id"]
    e = dict(os.environ, CONTEXTGIT_HOME=os.environ["CONTEXTGIT_HOME"], CONTEXTGIT_PROFILE="alice", CONTEXTGIT_WORKSPACE=wid, CONTEXTGIT_BRANCH="main")
    params = StdioServerParameters(command=sys.executable, args=["-m", "contextgit.mcp_server"], env=e)
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = _j.loads((await s.call_tool("request_handoff", {"to_agent": "codex", "prompt": "check perf"})).content[0].text)
    assert res["ok"] and res["handoff"]["status"] == "pending" and res["launched"] is False
    assert "contextgit handoff approve" in res["next_step"]
