"""`contextgit` command line interface."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import typer

from . import drafts as dr
from . import versioning as vs
from .client import ApiError, Client, profile_name, save_profile
from .render import render_context, render_diff

app = typer.Typer(help="Git for AI context: branch, experiment and merge context across Claude Code sessions.",
                  no_args_is_help=True)
admin = typer.Typer(help="Server operator commands (run on the trusted server host).", no_args_is_help=True)
drafts_app = typer.Typer(help="Local staged drafts (created by Claude via MCP).", no_args_is_help=True)
mr_app = typer.Typer(help="Merge requests.", no_args_is_help=True)
app.add_typer(admin, name="admin")
app.add_typer(drafts_app, name="drafts")
app.add_typer(mr_app, name="mr")

PROFILE = typer.Option(None, "--profile", "-p", help="Credential profile (env CONTEXTGIT_PROFILE).")
BIND_FILE = ".contextgit/binding.json"


def fail(msg: str, code: int = 1):
    typer.secho(f"error: {msg}", fg="red", err=True)
    raise typer.Exit(code)


def client(profile: str | None) -> Client:
    try:
        return Client.from_profile(profile)
    except ApiError as e:
        fail(e.detail)


def guarded(fn):
    from functools import wraps

    @wraps(fn)
    def inner(*a, **k):
        try:
            return fn(*a, **k)
        except ApiError as e:
            fail(e.detail)
    return inner


# ---------- binding ----------
def read_binding() -> dict:
    p = Path(BIND_FILE)
    return json.loads(p.read_text()) if p.exists() else {}


def resolve_target(workspace: str | None, branch: str | None) -> tuple[str, str]:
    b = read_binding()
    ws = workspace or os.environ.get("CONTEXTGIT_WORKSPACE") or b.get("workspace")
    br = branch or os.environ.get("CONTEXTGIT_BRANCH") or b.get("branch")
    if not ws or not br:
        fail("no workspace/branch configured; pass --workspace/--branch or run `contextgit use WORKSPACE BRANCH`")
    return ws, br


# ---------- admin / server ----------
@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000, db: str = typer.Option(None, help="SQLite path (env CONTEXTGIT_DB)"),
          insecure_cookies: bool = typer.Option(False, help="Allow non-Secure dashboard cookies (loopback testing only).")):
    """Run the shared backend."""
    import uvicorn

    from .api import create_app
    if host not in ("127.0.0.1", "localhost", "::1"):
        typer.secho("warning: non-loopback bind; put this behind HTTPS or a trusted private network.", fg="yellow", err=True)
    uvicorn.run(create_app(db, secure_cookies=not insecure_cookies), host=host, port=port)


@admin.command("create-user")
def create_user(handle: str, db: str = typer.Option(None, help="SQLite path (env CONTEXTGIT_DB)")):
    """Provision a user and print their token ONCE."""
    from . import service as svc
    from .db import init_db, make_engine, make_session_factory, transaction
    eng = make_engine(db)
    init_db(eng)
    try:
        with transaction(make_session_factory(eng)) as s:
            _, tok = svc.create_user(s, handle)
    except svc.ServiceError as e:
        fail(str(e))
    typer.echo(f"user {handle} created. Token (shown once; store it securely):")
    typer.echo(tok)


# ---------- identity ----------
@app.command()
def login(server: str = typer.Option(..., help="Server URL"), profile: str = PROFILE,
          token: str = typer.Option(None, help="Token (prefer the secure prompt)")):
    """Save credentials locally (0600). Token is prompted securely, not echoed."""
    name = profile_name(profile)
    tok = token or typer.prompt("ContextGit token", hide_input=True)
    try:
        me = Client(server, tok).me()
    except ApiError as e:
        fail(e.detail)
    save_profile(name, server, tok)
    typer.echo(f"logged in as {me['handle']} (profile {name})")


@app.command()
@guarded
def whoami(profile: str = PROFILE):
    """Show the authenticated user."""
    typer.echo(client(profile).me()["handle"])


def _snapshot_from_dir(d: Path) -> dict:
    entries, files = {}, {}
    ef = d / "entries.json"
    if ef.exists():
        entries = json.loads(ef.read_text())
    for p in sorted(d.rglob("*")):
        if p.is_file() and p.name != "entries.json" and not p.is_symlink():
            files[p.relative_to(d).as_posix()] = p.read_text(encoding="utf-8")
    return vs.normalize_snapshot({"entries": entries, "files": files})


@app.command("workspace")
@guarded
def workspace_cmd(action: str = typer.Argument(..., help="create | list | show"), name: str = typer.Argument(None),
                  from_dir: Path = typer.Option(None, "--from-dir", help="Dir with entries.json + Markdown files"),
                  profile: str = PROFILE):
    """workspace create NAME [--from-dir DIR] | list | show NAME"""
    c = client(profile)
    if action == "create":
        if not name:
            fail("name required")
        w = c.create_workspace(name, _snapshot_from_dir(from_dir) if from_dir else None)
        typer.echo(f"created workspace {w['name']} ({w['id']}) with main")
    elif action == "list":
        for w in c.workspaces():
            typer.echo(f"{w['name']}\t{w['role']}\t{w['id']}")
    elif action == "show":
        typer.echo(json.dumps(c.workspace(name), indent=2))
    else:
        fail("action must be create, list or show")


@app.command()
@guarded
def invite(workspace: str, role: str = "editor", profile: str = PROFILE):
    """Create a single-use invitation code (owner only)."""
    typer.echo(client(profile).invite(workspace, role))


@app.command()
@guarded
def join(code: str, profile: str = PROFILE):
    """Redeem an invitation."""
    r = client(profile).redeem(code)
    typer.echo(f"joined {r['workspace']} as {r['role']}")


# ---------- branches ----------
@app.command()
@guarded
def branch(name: str = typer.Argument(None), from_: str = typer.Option("main", "--from"),
           workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    """Create a branch (or list branches when NAME is omitted)."""
    ws = workspace or os.environ.get("CONTEXTGIT_WORKSPACE") or read_binding().get("workspace")
    if not ws:
        fail("no workspace; pass --workspace or run `contextgit use`")
    c = client(profile)
    if name:
        b = c.create_branch(ws, name, from_)
        typer.echo(f"created {b['name']} at {b['head']}")
        typer.echo(f"launch a clean session: contextgit start --workspace {ws} --branch {b['name']}")
    else:
        for b in c.branches(ws):
            typer.echo(f"{b['name']}\t{b['head']}\t{b['updated_at']}")


@app.command()
def use(workspace: str, branch: str):
    """Set the project-local default (gitignored .contextgit/binding.json)."""
    Path(".contextgit").mkdir(exist_ok=True)
    Path(BIND_FILE).write_text(json.dumps({"workspace": workspace, "branch": branch}))
    gi = Path(".gitignore")
    if not gi.exists() or ".contextgit/" not in gi.read_text():
        with gi.open("a") as f:
            f.write("\n.contextgit/\n")
    typer.echo(f"default for this project: {workspace}/{branch}")


@app.command()
@guarded
def status(workspace: str = typer.Option(None, "--workspace", "-w"), branch_: str = typer.Option(None, "--branch", "-b"),
           profile: str = PROFILE):
    """Show binding, loaded revision (if in a session) and remote head."""
    ws, br = resolve_target(workspace, branch_)
    ctx = client(profile).context(ws, br)["commit"]
    loaded = os.environ.get("CONTEXTGIT_LOADED_COMMIT")
    typer.echo(f"workspace={ws} branch={br} remote_head={ctx['id']}")
    if loaded:
        typer.echo(f"loaded={loaded} " + ("(up to date)" if loaded == ctx["id"] else "(STALE: newer context exists)"))


@app.command()
@guarded
def pull(workspace: str = typer.Option(None, "--workspace", "-w"), branch_: str = typer.Option(None, "--branch", "-b"),
         profile: str = PROFILE):
    """Print the latest context bundle."""
    ws, br = resolve_target(workspace, branch_)
    typer.echo(render_context(ws, br, client(profile).context(ws, br)["commit"]))


@app.command()
@guarded
def export(directory: Path, workspace: str = typer.Option(None, "--workspace", "-w"),
           branch_: str = typer.Option(None, "--branch", "-b"), profile: str = PROFILE):
    """Export context to a new directory (no overwrites, traversal-safe)."""
    ws, br = resolve_target(workspace, branch_)
    snap = client(profile).context(ws, br)["commit"]["snapshot"]
    root = directory.resolve()
    for p in snap["files"]:
        vs.validate_path(p)
        if (root / p).exists():
            fail(f"refusing to overwrite {p}")
    root.mkdir(parents=True, exist_ok=True)
    for p, content in snap["files"].items():
        t = (root / p).resolve()
        if root not in t.parents:
            fail("path escapes export directory")
        t.parent.mkdir(parents=True, exist_ok=True)
        t.write_text(content, encoding="utf-8")
    ef = root / "entries.json"
    if ef.exists():
        fail("refusing to overwrite entries.json")
    ef.write_text(json.dumps(snap["entries"], indent=2, sort_keys=True))
    typer.echo(f"exported to {root}")


@app.command("import")
@guarded
def import_cmd(directory: Path, workspace: str = typer.Option(None, "--workspace", "-w"),
               branch_: str = typer.Option(None, "--branch", "-b"), profile: str = PROFILE):
    """Stage (locally) the difference between a directory and the branch head; use without Claude."""
    ws, br = resolve_target(workspace, branch_)
    c = client(profile)
    cur = c.context(ws, br)["commit"]
    new = _snapshot_from_dir(directory)
    old = cur["snapshot"]
    patch = {
        "upsert_entries": {k: v for k, v in new["entries"].items() if old["entries"].get(k) != v},
        "delete_entries": [k for k in old["entries"] if k not in new["entries"]],
        "upsert_files": {k: v for k, v in new["files"].items() if old["files"].get(k) != v},
        "delete_files": [k for k in old["files"] if k not in new["files"]],
    }
    wi = c.workspace(ws)
    d = dr.stage(profile_name(profile), wi["id"], wi["name"], br, cur["id"], patch, note="imported from directory")
    typer.echo(f"staged draft {d['id']}; review with `contextgit drafts show {d['id']}`")


# ---------- drafts / commit ----------
def _draft_diff(c: Client, d: dict) -> dict:
    from .merge import diff_snapshots
    base = c.context(d["workspace_id"], d["base_head"])["commit"]["snapshot"]
    return diff_snapshots(base, vs.apply_patch(base, d["patch"]))


@drafts_app.command("list")
def drafts_list(profile: str = PROFILE):
    for d in dr.list_drafts(profile_name(profile)):
        typer.echo(f"{d['id']}\t{d['workspace']}/{d['branch']}\t{'published' if d['published'] else 'unpublished'}\t{d['created_at']}")


@drafts_app.command("show")
@guarded
def drafts_show(draft_id: str, profile: str = PROFILE):
    try:
        d = dr.load(profile_name(profile), draft_id)
    except KeyError as e:
        fail(str(e))
    typer.echo(f"draft {d['id']} for {d['workspace']}/{d['branch']} based on {d['base_head']}")
    typer.echo(render_diff(_draft_diff(client(profile), d)))


@app.command()
@guarded
def commit(draft_id: str, message: str = typer.Option(..., "-m", "--message"),
           yes: bool = typer.Option(False, "--yes", help="Skip the interactive confirmation (automation/tests only)."),
           profile: str = PROFILE):
    """Publish a reviewed local draft to its branch. Human-run; shows the real diff first."""
    pname = profile_name(profile)
    try:
        d = dr.load(pname, draft_id)
    except KeyError as e:
        fail(str(e))
    if d["profile"] != pname:
        fail("draft belongs to a different profile")
    if d["branch"] == "main":
        fail("refusing to commit to main; open a merge request instead")
    if d["published"]:
        fail("draft already published")
    c = client(profile)
    head = next((b["head"] for b in c.branches(d["workspace_id"]) if b["name"] == d["branch"]), None)
    if head != d["base_head"]:
        fail(f"draft is stale: branch moved to {head}; re-stage against the new head")
    typer.echo(render_diff(_draft_diff(c, d)))
    if not yes and not typer.confirm(f"Commit this to {d['workspace']}/{d['branch']}?"):
        fail("aborted", 2)
    r = c.commit(d["workspace_id"], d["branch"], d["base_head"], message, patch=d["patch"])
    dr.mark_published(pname, draft_id)
    typer.echo(("no changes; head unchanged " if r["noop"] else "committed ") + r["head"])


@app.command()
@guarded
def diff(a: str, b: str, workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    """Compare two refs (branch names or commit ids)."""
    ws = workspace or os.environ.get("CONTEXTGIT_WORKSPACE") or read_binding().get("workspace")
    if not ws:
        fail("no workspace")
    typer.echo(render_diff(client(profile).diff(ws, a, b)))


@app.command()
@guarded
def log(ref: str = typer.Argument("main"), workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    """Show history of a ref (merge commits list both parents)."""
    ws = workspace or os.environ.get("CONTEXTGIT_WORKSPACE") or read_binding().get("workspace")
    if not ws:
        fail("no workspace")
    for h in client(profile).history(ws, ref):
        mp = f" +{h['merge_parent'][:8]}" if h["merge_parent"] else ""
        typer.echo(f"{h['id'][:8]} <{(h['parent'] or '-')[:8]}{mp}> {h['author']}: {h['message']}")


# ---------- merge requests ----------
def _ws(workspace):
    ws = workspace or os.environ.get("CONTEXTGIT_WORKSPACE") or read_binding().get("workspace")
    if not ws:
        fail("no workspace; pass --workspace")
    return ws


def _show_mr(mr: dict):
    typer.echo(f"MR {mr['id']} {mr['source']} -> {mr['target']} [{mr['status']}] base={mr['base'][:8]} "
               f"target={mr['target_head'][:8]} source={mr['source_head'][:8]}")
    for ch in mr["clean_changes"]:
        typer.echo(f"  [{'x' if ch['selected'] else ' '}] {ch['change']:8} {ch['type']} {ch['id']}")
    for cf in mr["conflicts"]:
        typer.echo(f"  CONFLICT {cf['type']} {cf['id']}  resolution={cf['resolution']}")
        for side in ("base", "target", "source"):
            v = cf[side]
            shown = (v["value"] if isinstance(v, dict) else (v if v is None else v[:80])) if v is not None else "(missing)"
            typer.echo(f"      {side:6}: {shown}")
    for dup in mr.get("advisory_duplicates", []):
        typer.echo(f"  advisory: possible overlap {dup['keys']} ({dup['heuristic']})")
    typer.echo("  can_merge: " + str(mr["can_merge"]))


@mr_app.command("open")
@guarded
def mr_open(source: str = typer.Option(..., "--source"), target: str = typer.Option("main", "--target"),
            workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    _show_mr(client(profile).open_mr(_ws(workspace), source, target))


@mr_app.command("list")
@guarded
def mr_list(workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    for m in client(profile).mrs(_ws(workspace)):
        typer.echo(f"{m['id']}\t{m['source']}->{m['target']}\t{m['status']}\t{m['author']}")


@mr_app.command("show")
@guarded
def mr_show(mr_id: str, workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    _show_mr(client(profile).mr(_ws(workspace), mr_id))


@mr_app.command("resolve")
@guarded
def mr_resolve(mr_id: str, key: str = typer.Option(..., "--key", help="entry key or file path"),
               take_source: bool = False, keep_target: bool = False,
               custom_json: str = typer.Option(None, help="Custom entry JSON, or a JSON string for a file"),
               is_file: bool = typer.Option(False, "--file", help="KEY is a file path"),
               workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    """Resolve one conflict: --take-source | --keep-target | --custom-json."""
    if sum(map(bool, (take_source, keep_target, custom_json))) != 1:
        fail("choose exactly one of --take-source, --keep-target, --custom-json")
    res = {"type": "file" if is_file else "entry", "id": key,
           "choice": "take_source" if take_source else "keep_target" if keep_target else "custom"}
    if custom_json:
        res["value"] = json.loads(custom_json)
    _show_mr(client(profile).review(_ws(workspace), mr_id, resolutions=[res]))


@mr_app.command("select")
@guarded
def mr_select(mr_id: str, key: str = typer.Option(...), deselect: bool = False,
              is_file: bool = typer.Option(False, "--file"),
              workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    """Include/exclude one non-conflicting source change from the merge."""
    sel = {"type": "file" if is_file else "entry", "id": key, "selected": not deselect}
    _show_mr(client(profile).review(_ws(workspace), mr_id, selections=[sel]))


@mr_app.command("merge")
@guarded
def mr_merge(mr_id: str, workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    """Owner-approved merge. Partially merged history can hide excluded changes from later three-way merges."""
    r = client(profile).merge(_ws(workspace), mr_id)
    typer.echo(f"merged as {r['merged_commit']}")


# ---------- session launcher ----------
@app.command()
@guarded
def start(workspace: str = typer.Option(..., "--workspace", "-w"), branch_: str = typer.Option(..., "--branch", "-b"),
          agent: str = typer.Option("claude", "--agent", "-a", help="claude | codex | gemini"),
          profile: str = PROFILE, dry_run: bool = typer.Option(False, help="Print what would run and exit.")):
    """Launch a NEW interactive agent session (default claude) bound to workspace/branch; never resumes."""
    from . import agents as ag
    try:
        spec = ag.get(agent)
    except ValueError as e:
        fail(str(e))
    c = client(profile)
    ctx = c.context(workspace, branch_)["commit"]
    wi = c.workspace(workspace)
    env = dict(os.environ, CONTEXTGIT_WORKSPACE=wi["id"], CONTEXTGIT_WORKSPACE_NAME=wi["name"],
               CONTEXTGIT_BRANCH=branch_, CONTEXTGIT_PROFILE=profile_name(profile),
               CONTEXTGIT_LOADED_COMMIT=ctx["id"])
    exe = shutil.which(spec.exe)
    if dry_run:
        typer.echo(f"would run: {exe or spec.exe} (agent={agent} workspace={wi['name']} branch={branch_} commit={ctx['id']})")
        return
    if not exe:
        fail(f"`{spec.exe}` not found. Install it and log in with your own account, then retry.")
    typer.echo(f"starting clean {agent} session on {wi['name']}/{branch_} @ {ctx['id'][:8]}")
    if agent != "claude":
        typer.echo("note: context loads through the MCP get_context tool; ask the agent to call it first "
                   f"(see `contextgit agents setup {agent}`).")
    sys.exit(subprocess.call(ag.interactive_command(agent), env=env))  # no shell


agents_app = typer.Typer(help="Agent CLI adapters (Claude Code, Codex, Gemini).", no_args_is_help=True)
app.add_typer(agents_app, name="agents")


@agents_app.command("list")
def agents_list():
    """Show supported agents and whether each CLI is installed."""
    from . import agents as ag
    for n in ag.AGENT_NAMES:
        typer.echo(f"{n}\t{'installed' if ag.installed(n) else 'not found'}\t{ag.AGENTS[n].startup_context}")


@agents_app.command("setup")
def agents_setup(agent: str, snippet: bool = typer.Option(False, help="Print config that forwards session variables.")):
    """Print (never execute) the MCP registration command, or --snippet for config text."""
    import shlex

    from . import agents as ag
    exe = shutil.which("contextgit") or "contextgit"
    try:
        out = ag.config_snippet(agent, exe) if snippet else shlex.join(ag.register_command(agent, exe))
    except ValueError as e:
        fail(str(e))
    typer.echo(out)


handoff_app = typer.Typer(help="Cross-agent handoffs (approval, run).", no_args_is_help=True)
fanout_app = typer.Typer(help="Run several agents in parallel on one task, then merge via review.", no_args_is_help=True)
app.add_typer(handoff_app, name="handoff")
app.add_typer(fanout_app, name="fanout")


def _wsinfo(c, workspace):
    wi = c.workspace(_ws(workspace))
    return wi["id"], wi["name"]


@app.command()
@guarded
def autonomy(state: str = typer.Argument(..., help="on | off"), workspace: str = typer.Option(None, "--workspace", "-w"),
             profile: str = PROFILE):
    """Owner-only: allow agent-requested handoffs to launch without per-task approval."""
    if state not in ("on", "off"):
        fail("state must be on or off")
    r = client(profile).set_autonomy(_ws(workspace), state == "on")
    typer.echo(f"autonomous handoffs: {'ON' if r['autonomy_enabled'] else 'off'}")


@handoff_app.command("list")
@guarded
def handoff_list(task: str = typer.Option(None, "--task"), workspace: str = typer.Option(None, "--workspace", "-w"),
                 profile: str = PROFILE):
    for h in client(profile).handoffs(_ws(workspace), task):
        typer.echo(f"{h['id']}\t{h['task_id']}\t{h['from_agent']}->{h['to_agent']}\t{h['status']}\tdepth={h['depth']}\t{h['branch']}")


@handoff_app.command("approve")
@guarded
def handoff_approve(hid: str, workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    typer.echo(client(profile).decide_handoff(_ws(workspace), hid, True)["status"])


@handoff_app.command("reject")
@guarded
def handoff_reject(hid: str, workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    typer.echo(client(profile).decide_handoff(_ws(workspace), hid, False)["status"])


@handoff_app.command("run")
@guarded
def handoff_run(hid: str, workspace: str = typer.Option(None, "--workspace", "-w"),
                allow_writes: bool = typer.Option(False, help="Codex only: workspace-write sandbox."), profile: str = PROFILE):
    """Run one APPROVED handoff in your own logged-in agent CLI (headless, read-only by default)."""
    from . import runner
    c = client(profile)
    wid, wname = _wsinfo(c, workspace)
    h = next((x for x in c.handoffs(wid) if x["id"] == hid), None)
    if not h:
        fail("handoff not found")
    try:
        code = runner.run_handoff(c, wid, wname, h, profile_name(profile), allow_writes=allow_writes)
    except PermissionError as e:
        fail(str(e))
    typer.echo(f"{h['to_agent']} exited {code}; review staged drafts with `contextgit drafts list`")


@fanout_app.command("run")
@guarded
def fanout_run(task: str = typer.Option(..., "--task", help="Prompt given to every agent"),
               agents: str = typer.Option("claude,codex,gemini", "--agents"),
               task_id: str = typer.Option(None, "--task-id"), base: str = typer.Option("main", "--base"),
               allow_writes: bool = False, workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    """One branch per agent from the same base commit; all run in parallel (you started it, so no extra approval)."""
    import secrets
    from concurrent.futures import ThreadPoolExecutor

    from . import runner
    c = client(profile)
    wid, wname = _wsinfo(c, workspace)
    tid = task_id or "task-" + secrets.token_hex(3)
    names = [a.strip() for a in agents.split(",") if a.strip()]
    hs = [c.create_handoff(wid, from_agent="human", to_agent=a, prompt=task, task_id=tid, base_ref=base,
                           human_initiated=True) for a in names]
    for h in hs:
        typer.echo(f"{h['to_agent']}: branch {h['branch']} from {h['base_commit'][:8]}")
    pname = profile_name(profile)
    with ThreadPoolExecutor(max_workers=len(hs)) as ex:
        codes = list(ex.map(lambda h: runner.run_handoff(Client.from_profile(profile), wid, wname, h, pname,
                                                         allow_writes=allow_writes), hs))
    for h, code in zip(hs, codes):
        typer.echo(f"{h['to_agent']} exit={code}")
    typer.echo(f"next: contextgit fanout commit {tid}  (review + publish each agent's staged draft)")


@fanout_app.command("commit")
@guarded
def fanout_commit(task_id: str, yes: bool = typer.Option(False, "--yes", help="Skip confirmation (tests only)."),
                  workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    """Show and publish each agent's staged draft to ITS OWN branch (never main), one confirmation each."""
    c = client(profile)
    wid, _ = _wsinfo(c, workspace)
    pname = profile_name(profile)
    mine = {h["branch"]: h for h in c.handoffs(wid, task_id)}
    for d in dr.list_drafts(pname):
        if d["workspace_id"] != wid or d["branch"] not in mine or d["published"]:
            continue
        h = mine[d["branch"]]
        head = next(b["head"] for b in c.branches(wid) if b["name"] == d["branch"])
        if head != d["base_head"]:
            typer.echo(f"skip {d['id']}: stale"); continue
        typer.echo(f"--- {h['to_agent']} ({d['branch']}) ---")
        typer.echo(render_diff(_draft_diff(c, d)))
        if yes or typer.confirm(f"Commit {h['to_agent']}'s draft to {d['branch']}?"):
            c.commit(wid, d["branch"], head, f"{h['to_agent']}: {h['task_id']}", patch=d["patch"])
            dr.mark_published(pname, d["id"])
            typer.echo("committed")
    typer.echo(f"next: contextgit fanout synthesize {task_id} --agent claude")


@fanout_app.command("synthesize")
@guarded
def fanout_synthesize(task_id: str, agent: str = typer.Option("claude", "--agent"), allow_writes: bool = False,
                      workspace: str = typer.Option(None, "--workspace", "-w"), profile: str = PROFILE):
    """A chosen agent proposes ONE merged patch on a new branch from the per-agent branches. You review it as usual."""
    from . import runner
    c = client(profile)
    wid, wname = _wsinfo(c, workspace)
    branches = [h["branch"] for h in c.handoffs(wid, task_id) if h["from_agent"] == "human"]
    if len(branches) < 2:
        fail("need at least two agent branches for this task")
    prompt = (f"Synthesize the work of {len(branches)} agents into one proposal. Use diff_context to compare "
              f"main with each of: {', '.join(branches)}. Stage a single patch on YOUR branch that keeps points of "
              "agreement. Where agents disagree, keep each claim as a separate entry with status 'proposed' (or an "
              "open_question) and note which agent said it. Do not decide disagreements and do not mark anything accepted.")
    h = c.create_handoff(wid, from_agent="human", to_agent=agent, prompt=prompt, task_id=task_id, human_initiated=True)
    code = runner.run_handoff(c, wid, wname, h, profile_name(profile), allow_writes=allow_writes)
    typer.echo(f"synthesizer exit={code}; branch {h['branch']}. Review: contextgit drafts list")


@app.command()
def mcp():
    """Run the local stdio MCP bridge (register with `claude mcp add`)."""
    from .mcp_server import main
    main()


@app.command("hook")
def hook_cmd():
    """SessionStart hook entrypoint (reads JSON on stdin, prints hook JSON on stdout)."""
    from .hooks import main
    main()


if __name__ == "__main__":
    app()
