import json

import pytest
from typer.testing import CliRunner

from contextgit import drafts as dr
from contextgit.cli import app
from contextgit.client import Client, load_profile

R = CliRunner()


def E(value, kind="decision", status="accepted"):
    return {"kind": kind, "title": "t", "value": value, "status": status, "provenance": {}}


@pytest.fixture()
def env(server, tmp_path, monkeypatch):
    monkeypatch.setenv("CONTEXTGIT_HOME", str(tmp_path / "cfg"))
    monkeypatch.chdir(tmp_path)
    for k in ("CONTEXTGIT_TOKEN", "CONTEXTGIT_SERVER", "CONTEXTGIT_WORKSPACE", "CONTEXTGIT_BRANCH"):
        monkeypatch.delenv(k, raising=False)
    return server


def run(args, profile, **kw):
    r = R.invoke(app, args + ["--profile", profile], **kw)
    return r


def test_cli_end_to_end(env, tmp_path):
    for h in ("alice", "bob"):
        tok = env.user(h)
        r = R.invoke(app, ["login", "--server", env.url, "--profile", h], input=tok + "\n")
        assert r.exit_code == 0, r.output
        assert tok not in r.output
    prof = tmp_path / "cfg" / "profiles" / "alice.json"
    assert oct(prof.stat().st_mode & 0o777) == "0o600"

    init = tmp_path / "init"; init.mkdir()
    (init / "requirements.md").write_text("# Req\n")
    (init / "entries.json").write_text(json.dumps({"architecture.database": E("Undecided", status="proposed")}))
    r = run(["workspace", "create", "hack", "--from-dir", str(init)], "alice"); assert r.exit_code == 0, r.output
    code = run(["invite", "hack", "--role", "editor"], "alice").output.strip()
    assert run(["join", code], "bob").exit_code == 0
    assert run(["join", code], "bob").exit_code != 0  # single use

    assert run(["branch", "backend", "--from", "main", "-w", "hack"], "alice").exit_code == 0
    assert run(["branch", "perf", "--from", "main", "-w", "hack"], "bob").exit_code == 0

    a = Client.from_profile("alice")
    wid = a.workspace("hack")["id"]
    head = next(b["head"] for b in a.branches("hack") if b["name"] == "backend")
    d = dr.stage("alice", wid, "hack", "backend", head, {"upsert_entries": {"architecture.database": E("PostgreSQL")}})

    # confirmation required: answering "n" aborts and publishes nothing
    r = run(["commit", d["id"], "-m", "pg"], "alice", input="n\n")
    assert r.exit_code != 0 and "PostgreSQL" in r.output
    assert next(b["head"] for b in a.branches("hack") if b["name"] == "backend") == head
    # wrong profile cannot see/publish alice's draft
    assert run(["commit", d["id"], "-m", "x", "--yes"], "bob").exit_code != 0
    r = run(["commit", d["id"], "-m", "Record backend findings"], "alice", input="y\n")
    assert r.exit_code == 0, r.output
    # published draft cannot be re-used; stale draft refused
    assert run(["commit", d["id"], "-m", "again", "--yes"], "alice").exit_code != 0
    stale = dr.stage("alice", wid, "hack", "backend", head, {"upsert_entries": {"z": E("1")}})
    assert "stale" in run(["commit", stale["id"], "-m", "s", "--yes"], "alice").output
    # main refused
    mhead = next(b["head"] for b in a.branches("hack") if b["name"] == "main")
    dm = dr.stage("alice", wid, "hack", "main", mhead, {"upsert_entries": {"z": E("1")}})
    assert "main" in run(["commit", dm["id"], "-m", "m", "--yes"], "alice").output

    out = run(["diff", "main", "backend", "-w", "hack"], "alice").output
    assert "architecture.database" in out and "MODIFIED" in out
    r = run(["mr", "open", "--source", "backend", "-w", "hack"], "alice"); assert r.exit_code == 0, r.output
    mr_id = a.mrs("hack")[0]["id"]
    assert run(["mr", "merge", mr_id, "-w", "hack"], "bob").exit_code != 0
    assert run(["mr", "merge", mr_id, "-w", "hack"], "alice").exit_code == 0
    assert "PostgreSQL" in run(["pull", "-w", "hack", "-b", "main"], "bob").output
    assert "merge" in run(["log", "main", "-w", "hack"], "alice").output.lower()


def test_use_binding_and_export_safety(env, tmp_path):
    tok = env.user("alice")
    R.invoke(app, ["login", "--server", env.url, "--profile", "alice"], input=tok + "\n")
    Client.from_profile("alice").create_workspace("w", {"files": {"a.md": "x"}, "entries": {}})
    assert R.invoke(app, ["use", "w", "main"]).exit_code == 0
    assert ".contextgit/" in (tmp_path / ".gitignore").read_text()
    out = tmp_path / "exp"
    assert run(["export", str(out)], "alice").exit_code == 0 and (out / "a.md").read_text() == "x"
    assert run(["export", str(out)], "alice").exit_code != 0  # no silent overwrite
    r = run(["start", "-w", "w", "-b", "main", "--dry-run"], "alice")
    assert r.exit_code == 0 and "would run" in r.output
