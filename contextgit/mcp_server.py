"""Local stdio MCP bridge (official SDK, FastMCP). stdout is reserved for the protocol.

Agent-callable tools can read, branch, stage (local only) and open merge requests. Commits,
invitations and merge approval are deliberately NOT exposed here; humans do those via the CLI/dashboard.
"""
from __future__ import annotations

import os

from mcp.server.fastmcp import FastMCP

from . import drafts as dr
from . import versioning as vs
from .client import ApiError, Client, profile_name
from .merge import diff_snapshots
from .render import render_context, render_diff

mcp = FastMCP("contextgit")


def _client() -> Client:
    return Client.from_profile(os.environ.get("CONTEXTGIT_PROFILE"))


def _binding(workspace: str | None, branch: str | None) -> tuple[str, str]:
    from .cli import read_binding  # project-local default, lowest precedence
    b = read_binding()
    ws = workspace or os.environ.get("CONTEXTGIT_WORKSPACE") or b.get("workspace")
    br = branch or os.environ.get("CONTEXTGIT_BRANCH") or b.get("branch")
    if not ws or not br:
        raise ValueError("No ContextGit workspace/branch bound. Start via `contextgit start` or pass them explicitly.")
    return ws, br


def _err(e: ApiError) -> dict:
    return {"ok": False, "status": e.status, "error": e.detail}


@mcp.tool()
def context_status(workspace: str | None = None, branch: str | None = None) -> dict:
    """Active workspace/branch, the commit loaded at session start, the remote head, and whether it is stale."""
    try:
        ws, br = _binding(workspace, branch)
        remote = _client().context(ws, br)["commit"]["id"]
    except (ApiError, ValueError) as e:
        return {"ok": False, "error": str(e)}
    loaded = os.environ.get("CONTEXTGIT_LOADED_COMMIT")
    return {"ok": True, "workspace": ws, "branch": br, "loaded_commit": loaded, "remote_head": remote,
            "stale": bool(loaded and loaded != remote),
            "note": "Pulling adds newer context but cannot remove older context from this conversation."}


@mcp.tool()
def get_context(ref: str | None = None, workspace: str | None = None, max_chars: int = 24000) -> dict:
    """Fetch context for a branch name or pinned commit id. Returns bounded Markdown plus structured entries."""
    try:
        ws, br = _binding(workspace, ref)
        c = _client().context(ws, br)["commit"]
    except (ApiError, ValueError) as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "commit": c["id"], "markdown": render_context(ws, br, c, min(max_chars, 200_000)),
            "entries": c["snapshot"]["entries"], "files": sorted(c["snapshot"]["files"])}


@mcp.tool()
def list_branches(workspace: str | None = None) -> dict:
    """Branch names, heads and timestamps."""
    try:
        ws, _ = _binding(workspace, "x")
        return {"ok": True, "branches": _client().branches(ws)}
    except (ApiError, ValueError) as e:
        return {"ok": False, "error": str(e)}


@mcp.tool()
def create_branch(name: str, from_ref: str, workspace: str | None = None) -> dict:
    """Create an experiment branch from an explicit ref. Does NOT change this session's binding or history."""
    try:
        ws, _ = _binding(workspace, "x")
        b = _client().create_branch(ws, name, from_ref)
    except ApiError as e:
        return _err(e)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "branch": b,
            "next_step": f"Run in a shell: contextgit start --workspace {ws} --branch {name}  (this session is unchanged)"}


@mcp.tool()
def diff_context(from_ref: str, to_ref: str, workspace: str | None = None) -> dict:
    """Compare two refs (entries and unified file diffs)."""
    try:
        ws, _ = _binding(workspace, "x")
        d = _client().diff(ws, from_ref, to_ref)
    except (ApiError, ValueError) as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "text": render_diff(d), "diff": d}


@mcp.tool()
def context_history(ref: str | None = None, limit: int = 20, workspace: str | None = None) -> dict:
    """Bounded commit history of a ref."""
    try:
        ws, br = _binding(workspace, ref)
        return {"ok": True, "history": _client().history(ws, br, min(max(limit, 1), 100))}
    except (ApiError, ValueError) as e:
        return {"ok": False, "error": str(e)}


@mcp.tool()
def stage_context(patch: dict, expected_head: str, branch: str | None = None, workspace: str | None = None,
                  note: str = "") -> dict:
    """Validate a proposed patch and save it LOCALLY as a draft. Nothing is published.

    patch keys: upsert_entries {key: {kind,title,value,status,provenance}}, delete_entries [key],
    upsert_files {path: text}, delete_files [path]. Reuse existing keys for the same concept; never turn
    hypotheses into status=accepted facts. The human reviews and publishes with `contextgit commit DRAFT_ID`.
    """
    try:
        ws, br = _binding(workspace, branch)
        if br == "main":
            return {"ok": False, "error": "main is protected; stage on an experiment branch and open a merge request"}
        c = _client()
        wi = c.workspace(ws)
        current = next((b["head"] for b in c.branches(ws) if b["name"] == br), None)
        if current is None:
            return {"ok": False, "error": f"unknown branch {br}"}
        if current != expected_head:
            return {"ok": False, "status": 409, "error": f"stale: branch head is {current}, expected {expected_head}"}
        base = c.context(ws, expected_head)["commit"]["snapshot"]
        new = vs.apply_patch(base, patch)  # validates entries, paths, sizes
        d = diff_snapshots(base, new)
        if not d["entries"] and not d["files"]:
            return {"ok": False, "error": "patch makes no changes"}
        draft = dr.stage(profile_name(os.environ.get("CONTEXTGIT_PROFILE")), wi["id"], wi["name"], br,
                         expected_head, patch, note=note)
    except ApiError as e:
        return _err(e)
    except (ValueError, KeyError) as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "draft_id": draft["id"], "published": False, "diff": render_diff(d),
            "human_step": f"Review and publish OUTSIDE Claude: contextgit commit {draft['id']} -m '<message>'"}


@mcp.tool()
def open_merge_request(source: str, target: str = "main", workspace: str | None = None) -> dict:
    """Open a merge proposal. Only call after the user asks. Owner approval happens outside Claude."""
    try:
        ws, _ = _binding(workspace, "x")
        mr = _client().open_mr(ws, source, target)
    except ApiError as e:
        return _err(e)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "merge_request": _summ(mr),
            "human_step": f"Review: contextgit mr show {mr['id']} -w {ws}  (owner merges with `contextgit mr merge`)"}


@mcp.tool()
def get_merge_request(mr_id: str, workspace: str | None = None) -> dict:
    """Reviewed changes and unresolved conflicts of a merge request."""
    try:
        ws, _ = _binding(workspace, "x")
        return {"ok": True, "merge_request": _summ(_client().mr(ws, mr_id))}
    except ApiError as e:
        return _err(e)
    except ValueError as e:
        return {"ok": False, "error": str(e)}


@mcp.tool()
def request_handoff(to_agent: str, prompt: str, task_id: str | None = None, base_ref: str = "main",
                    workspace: str | None = None) -> dict:
    """Ask another agent (claude | codex | gemini) to work on a task on its own branch.

    Guardrails are enforced by the server: depth <= 2, <= 6 handoffs per task. Unless the workspace owner
    enabled autonomy, the request stays 'pending' until a human approves it with `contextgit handoff approve`.
    The other agent can only stage drafts; it cannot commit or merge. Only call when the task clearly needs it.
    """
    from . import runner
    try:
        ws, _ = _binding(workspace, "x")
        env = os.environ
        h = _client().create_handoff(
            ws, from_agent=env.get("CONTEXTGIT_AGENT", "claude"), to_agent=to_agent, prompt=prompt,
            task_id=task_id or env.get("CONTEXTGIT_TASK_ID") or "task-" + os.urandom(3).hex(),
            base_ref=base_ref, parent_id=env.get("CONTEXTGIT_HANDOFF_ID"))
        launched = False
        if h["status"] == "approved":
            runner.launch_detached(h["id"], ws, profile_name(env.get("CONTEXTGIT_PROFILE")))
            launched = True
    except ApiError as e:
        return _err(e)
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    return {"ok": True, "handoff": h, "launched": launched,
            "next_step": None if launched else f"Human approval needed: contextgit handoff approve {h['id']} -w {ws}"}


@mcp.tool()
def list_handoffs(task_id: str | None = None, workspace: str | None = None) -> dict:
    """Handoffs in this workspace (optionally one task) with their status."""
    try:
        ws, _ = _binding(workspace, "x")
        return {"ok": True, "handoffs": _client().handoffs(ws, task_id)}
    except (ApiError, ValueError) as e:
        return {"ok": False, "error": str(e)}


def _summ(mr: dict) -> dict:
    return {k: mr[k] for k in ("id", "source", "target", "status", "base", "source_head", "target_head",
                               "clean_changes", "conflicts", "advisory_duplicates", "can_merge") if k in mr}


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
