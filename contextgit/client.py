"""Typed HTTP client shared by the CLI and the MCP bridge. Never logs auth headers."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import httpx


class ApiError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(f"{status}: {detail}")
        self.status, self.detail = status, detail


def config_dir() -> Path:
    base = os.environ.get("CONTEXTGIT_HOME") or os.path.join(
        os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config")), "contextgit")
    p = Path(base)
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p


def profile_name(explicit: str | None = None) -> str:
    return explicit or os.environ.get("CONTEXTGIT_PROFILE") or "default"


def save_profile(name: str, server: str, token: str) -> Path:
    d = config_dir() / "profiles"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    f = d / f"{name}.json"
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"server": server, "token": token}, fh)
    os.chmod(f, stat.S_IRUSR | stat.S_IWUSR)
    return f


def load_profile(name: str) -> dict:
    env_tok, env_srv = os.environ.get("CONTEXTGIT_TOKEN"), os.environ.get("CONTEXTGIT_SERVER")
    if env_tok and env_srv:
        return {"server": env_srv, "token": env_tok}
    f = config_dir() / "profiles" / f"{name}.json"
    if not f.exists():
        raise ApiError(401, f"no profile {name!r}; run `contextgit login --profile {name}`")
    return json.loads(f.read_text())


class Client:
    def __init__(self, server: str, token: str, *, transport: httpx.BaseTransport | None = None,
                 timeout: float = 10.0):
        self._c = httpx.Client(base_url=server.rstrip("/"), timeout=timeout, transport=transport,
                               headers={"Authorization": f"Bearer {token}"})

    @classmethod
    def from_profile(cls, name: str | None = None, **kw) -> Client:
        p = load_profile(profile_name(name))
        return cls(p["server"], p["token"], **kw)

    def _req(self, method: str, path: str, **kw):
        try:
            r = self._c.request(method, path, **kw)
        except httpx.HTTPError as e:  # message excludes headers
            raise ApiError(0, f"cannot reach server: {type(e).__name__}") from None
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except Exception:
                detail = r.text[:200]
            raise ApiError(r.status_code, str(detail))
        return r.json()

    def me(self): return self._req("GET", "/me")
    def workspaces(self): return self._req("GET", "/workspaces")
    def create_workspace(self, name, snapshot=None): return self._req("POST", "/workspaces", json={"name": name, "snapshot": snapshot})
    def workspace(self, ws): return self._req("GET", f"/workspaces/{ws}")
    def invite(self, ws, role="editor"): return self._req("POST", f"/workspaces/{ws}/invitations", json={"role": role})["code"]
    def redeem(self, code): return self._req("POST", "/invitations/redeem", json={"code": code})
    def branches(self, ws): return self._req("GET", f"/workspaces/{ws}/branches")
    def create_branch(self, ws, name, from_ref="main"): return self._req("POST", f"/workspaces/{ws}/branches", json={"name": name, "from_ref": from_ref})
    def context(self, ws, ref): return self._req("GET", f"/workspaces/{ws}/branches/{ref}/context")
    def history(self, ws, ref, limit=50): return self._req("GET", f"/workspaces/{ws}/history", params={"ref": ref, "limit": limit})
    def graph(self, ws): return self._req("GET", f"/workspaces/{ws}/graph")
    def diff(self, ws, a, b): return self._req("GET", f"/workspaces/{ws}/diff", params={"from_ref": a, "to_ref": b})

    def commit(self, ws, branch, expected_head, message, patch=None, snapshot=None):
        return self._req("POST", f"/workspaces/{ws}/branches/{branch}/commits",
                         json={"expected_head": expected_head, "message": message, "patch": patch, "snapshot": snapshot})

    def open_mr(self, ws, source, target="main"): return self._req("POST", f"/workspaces/{ws}/merge-requests", json={"source": source, "target": target})
    def mrs(self, ws): return self._req("GET", f"/workspaces/{ws}/merge-requests")
    def mr(self, ws, mr_id): return self._req("GET", f"/workspaces/{ws}/merge-requests/{mr_id}")
    def review(self, ws, mr_id, selections=(), resolutions=()):
        return self._req("POST", f"/workspaces/{ws}/merge-requests/{mr_id}/review",
                         json={"selections": list(selections), "resolutions": list(resolutions)})
    def merge(self, ws, mr_id): return self._req("POST", f"/workspaces/{ws}/merge-requests/{mr_id}/merge")

    def set_autonomy(self, ws, enabled): return self._req("POST", f"/workspaces/{ws}/autonomy", json={"enabled": enabled})
    def handoffs(self, ws, task_id=None): return self._req("GET", f"/workspaces/{ws}/handoffs", params={"task_id": task_id} if task_id else None)
    def create_handoff(self, ws, **body): return self._req("POST", f"/workspaces/{ws}/handoffs", json=body)
    def decide_handoff(self, ws, hid, approve): return self._req("POST", f"/workspaces/{ws}/handoffs/{hid}/{'approve' if approve else 'reject'}")
    def report_handoff(self, ws, hid, status, exit_code=None): return self._req("POST", f"/workspaces/{ws}/handoffs/{hid}/report", json={"status": status, "exit_code": exit_code})
