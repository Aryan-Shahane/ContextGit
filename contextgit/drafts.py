"""Local-only staged drafts, scoped per profile/workspace/branch. Never published by staging."""
from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path

from .client import config_dir


def _root(profile: str) -> Path:
    p = config_dir() / "drafts" / profile
    p.mkdir(parents=True, exist_ok=True, mode=0o700)
    return p


def stage(profile: str, workspace_id: str, workspace: str, branch: str, base_head: str, patch: dict,
          session_id: str | None = None, note: str = "") -> dict:
    draft = {"id": "d_" + secrets.token_hex(6), "profile": profile, "workspace_id": workspace_id,
             "workspace": workspace, "branch": branch, "base_head": base_head, "patch": patch,
             "session_id": session_id, "note": note, "published": False,
             "created_at": datetime.now(timezone.utc).isoformat()}
    f = _root(profile) / f"{draft['id']}.json"
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(draft, fh, indent=1)
    return draft


def load(profile: str, draft_id: str) -> dict:
    if not draft_id.replace("_", "").isalnum():
        raise KeyError(draft_id)
    f = _root(profile) / f"{draft_id}.json"
    if not f.exists():
        raise KeyError(f"no draft {draft_id!r} for profile {profile!r}")
    return json.loads(f.read_text())


def list_drafts(profile: str) -> list[dict]:
    out = [json.loads(f.read_text()) for f in sorted(_root(profile).glob("d_*.json"))]
    return out


def mark_published(profile: str, draft_id: str) -> None:
    d = load(profile, draft_id)
    d["published"] = True
    f = _root(profile) / f"{draft_id}.json"
    f.write_text(json.dumps(d, indent=1))
    os.chmod(f, 0o600)
