#!/usr/bin/env python3
"""End-to-end demo: both scenarios over real authenticated HTTP against an isolated temp server.

All fixtures are FICTIONAL. Usage: python scripts/demo.py [--keep]
"""
from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from contextgit.cli import _snapshot_from_dir  # noqa: E402
from contextgit.client import Client, save_profile  # noqa: E402
from contextgit.render import render_diff  # noqa: E402

CHECKS = 0


def check(cond, msg):
    global CHECKS
    CHECKS += 1
    print(("  PASS " if cond else "  FAIL ") + msg)
    if not cond:
        raise AssertionError(msg)


def E(value, kind="decision", status="accepted", source="demo experiment"):
    return {"kind": kind, "title": value, "value": value, "status": status, "provenance": {"source": source}}


def head(c, ws, name):
    return next(b["head"] for b in c.branches(ws) if b["name"] == name)


def entries(c, ws, ref):
    return c.context(ws, ref)["commit"]["snapshot"]["entries"]


def run_hackathon(alice: Client, bob: Client) -> dict:
    print("\n=== Scenario A: hackathon (fictional) ===")
    alice.create_workspace("hackathon", _snapshot_from_dir(ROOT / "examples/hackathon/initial"))
    ws = "hackathon"
    code = alice.invite(ws, "editor")
    check(bob.redeem(code)["role"] == "editor", "Bob joined as editor with a single-use invitation")
    try:
        bob.redeem(code)
        check(False, "invitation reuse rejected")
    except Exception:
        check(True, "invitation reuse rejected")
    c0 = head(alice, ws, "main")
    print(f"  C0 = {c0}")
    alice.create_branch(ws, "backend-experiment", "main")
    bob.create_branch(ws, "performance-experiment", "main")
    ra = alice.commit(ws, "backend-experiment", c0, "Choose PostgreSQL and JWT auth", patch={"upsert_entries": {
        "architecture.auth": E("JWT with refresh tokens", source="auth spike"),
        "architecture.database": E("PostgreSQL", source="backend experiment")}})
    rb = bob.commit(ws, "performance-experiment", c0, "Add Redis cache; try MongoDB", patch={"upsert_entries": {
        "architecture.cache": E("Redis read-through cache", source="load test"),
        "architecture.database": E("MongoDB", source="perf experiment")}})
    print(f"  backend-experiment -> {ra['head']}\n  performance-experiment -> {rb['head']}")
    check(head(alice, ws, "main") == c0, "main unchanged while branches diverge")
    check(entries(bob, ws, "performance-experiment")["architecture.database"]["value"] == "MongoDB", "Bob's branch has MongoDB")
    check("architecture.cache" not in entries(alice, ws, "backend-experiment"), "branch isolation: Alice has no cache entry")
    print(render_diff(alice.diff(ws, "main", "backend-experiment")))

    mr1 = alice.open_mr(ws, "backend-experiment", "main")
    check(mr1["base"] == c0 and not mr1["conflicts"], "MR1 base is C0 and has no conflicts")
    merged1 = alice.merge(ws, mr1["id"])
    m1 = merged1["merged_commit"]
    main1 = entries(alice, ws, "main")
    check(main1["architecture.database"]["value"] == "PostgreSQL" and "architecture.auth" in main1 and "architecture.cache" not in main1,
          "main has auth + PostgreSQL, no cache after MR1")

    mr2 = bob.open_mr(ws, "performance-experiment", "main")
    check(mr2["base"] == c0, "second MR common ancestor is C0")
    check([c["id"] for c in mr2["conflicts"]] == ["architecture.database"], "database conflict detected")
    check([c["id"] for c in mr2["clean_changes"]] == ["architecture.cache"], "cache change is non-conflicting")
    print(f"  conflict: base={mr2['conflicts'][0]['base']['value']} target={mr2['conflicts'][0]['target']['value']} source={mr2['conflicts'][0]['source']['value']}")
    try:
        bob.merge(ws, mr2["id"])
        check(False, "editor cannot merge into main")
    except Exception:
        check(True, "editor cannot merge into main")
    alice.review(ws, mr2["id"], resolutions=[{"type": "entry", "id": "architecture.database", "choice": "keep_target"}])
    m2 = alice.merge(ws, mr2["id"])["merged_commit"]
    final = entries(alice, ws, "main")
    check(final["architecture.database"]["value"] == "PostgreSQL" and {"architecture.auth", "architecture.cache"} <= set(final),
          "main has auth, cache and PostgreSQL")
    check(entries(bob, ws, "performance-experiment")["architecture.database"]["value"] == "MongoDB", "Bob's historical snapshot still MongoDB")
    mc = alice.context(ws, "main")["commit"]
    check(mc["id"] == m2 and mc["merge_parent"] == rb["head"] and mc["parent"] == m1, "merge commit records both parents")
    print("  history of main:")
    for h in alice.history(ws, "main"):
        print(f"    {h['id'][:8]} parents={(h['parent'] or '-')[:8]},{(h['merge_parent'] or '-')[:8]} {h['message']}")
    return {"workspace": ws, "main": m2}


def run_resume(owner: Client) -> None:
    print("\n=== Scenario B: personal resume context (fictional) ===")
    ws = "resume-private"
    owner.create_workspace(ws, _snapshot_from_dir(ROOT / "examples/resume/initial"))
    m0 = head(owner, ws, "main")
    master = owner.context(ws, "main")["commit"]["snapshot"]
    for name, company in (("tesla-backend", "Tesla"), ("nvidia-ai", "NVIDIA")):
        owner.create_branch(ws, name, "main")
        owner.commit(ws, name, m0, f"Tailor for {company}", patch={
            "upsert_entries": {f"emphasis.{name}": {"kind": "preference", "title": f"Emphasis for {company}", "value": "Lead with reliability work", "status": "proposed", "provenance": {"source": "tailoring suggestion"}}},
            "upsert_files": {f"drafts/{name}-cover-letter.md": f"# Draft for {company}\nJob-specific; not for master.\n"}})
    check(head(owner, ws, "main") == m0 and owner.context(ws, "main")["commit"]["snapshot"] == master, "master context unchanged by tailoring branches")

    h = head(owner, ws, "tesla-backend")
    owner.commit(ws, "tesla-backend", h, "Record newly verified accomplishment", patch={"upsert_entries": {
        "experience.acme.latency-win": {"kind": "fact", "title": "Reduced p95 latency", "value": "Reduced order API p95 latency from 800ms to 320ms (verified from Acme dashboards by owner).", "status": "accepted", "provenance": {"source": "verified by owner (fictional)"}}}})
    mr = owner.open_mr(ws, "tesla-backend", "main")
    sels = [{"type": c["type"], "id": c["id"], "selected": c["id"] == "experience.acme.latency-win"} for c in mr["clean_changes"]]
    mr = owner.review(ws, mr["id"], selections=sels)
    print("  selected:", [c["id"] for c in mr["clean_changes"] if c["selected"]])
    print("  excluded:", [c["id"] for c in mr["clean_changes"] if not c["selected"]])
    owner.merge(ws, mr["id"])
    snap = owner.context(ws, "main")["commit"]["snapshot"]
    check("experience.acme.latency-win" in snap["entries"], "main contains the verified accomplishment")
    check(not any(p.startswith("drafts/") for p in snap["files"]) and "emphasis.tesla-backend" not in snap["entries"],
          "main excludes job-specific draft files and suggestions")
    check(all(snap["entries"][k] == master["entries"][k] for k in master["entries"]), "original master entries are untouched")
    check("drafts/tesla-backend-cover-letter.md" in owner.context(ws, "tesla-backend")["commit"]["snapshot"]["files"],
          "excluded draft remains on its source branch")


async def mcp_check(home: str, ws_id: str, expect: str) -> None:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    for profile in ("alice", "bob"):
        env = dict(os.environ, CONTEXTGIT_HOME=home, CONTEXTGIT_PROFILE=profile, CONTEXTGIT_WORKSPACE=ws_id, CONTEXTGIT_BRANCH="main")
        env.pop("CONTEXTGIT_TOKEN", None)
        params = StdioServerParameters(command=sys.executable, args=["-m", "contextgit.mcp_server"], env=env)
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                res = json.loads((await s.call_tool("get_context", {})).content[0].text)
        check(res["commit"] == expect and {"architecture.auth", "architecture.cache"} <= set(res["entries"]),
              f"real MCP client ({profile}): fresh main context includes both contributions")


def main() -> None:
    tmp = tempfile.mkdtemp(prefix="contextgit-demo-")
    home, db = os.path.join(tmp, "cfg"), os.path.join(tmp, "demo.db")
    os.environ["CONTEXTGIT_HOME"] = home
    for k in ("CONTEXTGIT_TOKEN", "CONTEXTGIT_SERVER"):
        os.environ.pop(k, None)
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    url = f"http://127.0.0.1:{port}"
    base = [sys.executable, "-m", "contextgit.cli"]
    toks = {}
    for h in ("alice", "bob"):
        out = subprocess.run(base + ["admin", "create-user", h, "--db", db], capture_output=True, text=True, check=True).stdout
        toks[h] = out.strip().splitlines()[-1]
        save_profile(h, url, toks[h])
    server = subprocess.Popen(base + ["serve", "--port", str(port), "--db", db, "--insecure-cookies"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                if httpx.get(url + "/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        print(f"Isolated server {url} (temp dir {tmp}); all data is fictional.")
        alice, bob = Client(url, toks["alice"]), Client(url, toks["bob"])
        info = run_hackathon(alice, bob)
        wid = alice.workspace(info["workspace"])["id"]
        asyncio.run(mcp_check(home, wid, info["main"]))
        run_resume(alice)
        print(f"\nAll {CHECKS} assertions passed.")
    finally:
        server.terminate()
        server.wait(10)


if __name__ == "__main__":
    main()
