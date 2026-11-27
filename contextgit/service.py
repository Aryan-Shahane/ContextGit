"""Authoritative business logic. Every function takes an open SQLAlchemy session and an actor."""
from __future__ import annotations

import hashlib
import json
import re
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update

from . import merge as mg
from . import versioning as vs
from .models import (
    ApiToken,
    AuditEvent,
    Branch,
    Commit,
    Handoff,
    Invitation,
    Membership,
    MergeRequest,
    User,
    WebSession,
    Workspace,
)

ROLE_RANK = {"viewer": 1, "editor": 2, "owner": 3}
BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/]{0,98}$")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._\-]{0,99}$")
HANDLE_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]{0,31}$")
MAIN = "main"


class ServiceError(Exception):
    status = 400


class NotFound(ServiceError):
    status = 404


class Forbidden(ServiceError):
    status = 403


class Conflict(ServiceError):
    status = 409


class Unauthorized(ServiceError):
    status = 401


def now() -> datetime:
    return datetime.now(UTC)


def _aware(d: datetime) -> datetime:
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def audit(s, ws_id, actor_id, op, entity=None):
    s.add(AuditEvent(workspace_id=ws_id, actor_id=actor_id, operation=op, entity_id=entity))


# ---------------- users / auth ----------------
def create_user(s, handle: str) -> tuple[User, str]:
    if not HANDLE_RE.match(handle):
        raise ServiceError("handle must match [a-z0-9_-]{1,32}")
    if s.scalar(select(User).where(User.handle == handle)):
        raise Conflict("handle already exists")
    u = User(handle=handle)
    s.add(u)
    s.flush()
    token = "cgt_" + secrets.token_urlsafe(32)
    s.add(ApiToken(user_id=u.id, token_hash=sha(token)))
    audit(s, None, u.id, "user.create", u.id)
    return u, token


def authenticate(s, token: str) -> User:
    if not token:
        raise Unauthorized("missing credentials")
    h = sha(token)
    row = s.scalar(select(ApiToken).where(ApiToken.token_hash == h))
    # hash lookup on a digest of a high-entropy secret; compare again in constant time
    if not row or not secrets.compare_digest(row.token_hash, h):
        raise Unauthorized("invalid credentials")
    return s.get(User, row.user_id)


SESSION_TTL = timedelta(hours=8)


def create_web_session(s, user: User) -> tuple[str, str]:
    raw = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(24)
    s.add(WebSession(session_hash=sha(raw), csrf_token=csrf, user_id=user.id, expires_at=now() + SESSION_TTL))
    return raw, csrf


def get_web_session(s, raw: str | None):
    if not raw:
        return None
    ws = s.scalar(select(WebSession).where(WebSession.session_hash == sha(raw)))
    if not ws or _aware(ws.expires_at) < now():
        return None
    return ws


def delete_web_session(s, raw: str | None):
    if raw:
        ws = s.scalar(select(WebSession).where(WebSession.session_hash == sha(raw)))
        if ws:
            s.delete(ws)


# ---------------- membership ----------------
def role_of(s, user_id: str, ws_id: str) -> str | None:
    m = s.scalar(select(Membership).where(Membership.workspace_id == ws_id, Membership.user_id == user_id))
    return m.role if m else None


def require_role(s, user: User, ws_id: str, minimum: str) -> str:
    r = role_of(s, user.id, ws_id)
    if r is None:
        raise NotFound("workspace not found")  # do not leak existence
    if ROLE_RANK[r] < ROLE_RANK[minimum]:
        raise Forbidden(f"requires role {minimum}")
    return r


def _ws_id(s, user: User, ref: str) -> str:
    """Accept workspace id or unique name; only for workspaces the user belongs to."""
    w = s.get(Workspace, ref) or s.scalar(select(Workspace).where(Workspace.name == ref))
    if not w or role_of(s, user.id, w.id) is None:
        raise NotFound("workspace not found")
    return w.id


resolve_workspace = _ws_id


# ---------------- workspaces ----------------
def _snap(c: Commit) -> dict:
    return json.loads(c.snapshot_json)


def _new_commit(s, ws_id, parent, merge_parent, author_id, message, snapshot) -> Commit:
    if len(message) > 1000 or not message.strip():
        raise ServiceError("message must be 1-1000 characters")
    n = s.scalar(select(func.count()).select_from(Commit).where(Commit.workspace_id == ws_id)) or 0
    c = Commit(workspace_id=ws_id, parent_id=parent, merge_parent_id=merge_parent, author_id=author_id,
               message=message.strip(), snapshot_hash=vs.snapshot_hash(snapshot),
               snapshot_json=vs.canonical_json(snapshot), seq=n + 1)
    s.add(c)
    s.flush()
    return c


def create_workspace(s, user: User, name: str, snapshot: dict | None) -> Workspace:
    if not NAME_RE.match(name):
        raise ServiceError("invalid workspace name")
    if s.scalar(select(Workspace).where(Workspace.name == name)):
        raise Conflict("workspace name already exists")
    snap = vs.normalize_snapshot(snapshot or vs.empty_snapshot())
    w = Workspace(name=name, owner_id=user.id)
    s.add(w)
    s.flush()
    s.add(Membership(workspace_id=w.id, user_id=user.id, role="owner"))
    c0 = _new_commit(s, w.id, None, None, user.id, "Initial context", snap)
    s.add(Branch(workspace_id=w.id, name=MAIN, head_commit_id=c0.id, creator_id=user.id))
    audit(s, w.id, user.id, "workspace.create", w.id)
    return w


def list_workspaces(s, user: User) -> list[dict]:
    rows = s.execute(select(Workspace, Membership.role).join(Membership, Membership.workspace_id == Workspace.id)
                     .where(Membership.user_id == user.id).order_by(Workspace.name)).all()
    return [{"id": w.id, "name": w.name, "role": r, "created_at": w.created_at.isoformat()} for w, r in rows]


def workspace_info(s, user: User, ref: str) -> dict:
    ws_id = _ws_id(s, user, ref)
    w = s.get(Workspace, ws_id)
    members = s.execute(select(User.handle, Membership.role).join(Membership, Membership.user_id == User.id)
                        .where(Membership.workspace_id == ws_id)).all()
    return {"id": w.id, "name": w.name, "role": role_of(s, user.id, ws_id),
            "members": [{"handle": h, "role": r} for h, r in members]}


# ---------------- invitations ----------------
def create_invitation(s, user: User, ws_id: str, role: str, ttl_hours: int = 72) -> str:
    require_role(s, user, ws_id, "owner")
    if role not in ("editor", "viewer"):
        raise ServiceError("role must be editor or viewer")
    code = "cgi_" + secrets.token_urlsafe(24)
    s.add(Invitation(workspace_id=ws_id, token_hash=sha(code), role=role, created_by=user.id,
                     expires_at=now() + timedelta(hours=ttl_hours)))
    audit(s, ws_id, user.id, "invitation.create")
    return code


def redeem_invitation(s, user: User, code: str) -> dict:
    inv = s.scalar(select(Invitation).where(Invitation.token_hash == sha(code or "")))
    if not inv or _aware(inv.expires_at) < now():
        raise NotFound("invitation invalid or expired")
    # single-use via atomic conditional update
    res = s.execute(update(Invitation).where(Invitation.id == inv.id, Invitation.redeemed_at.is_(None))
                    .values(redeemed_at=now(), redeemed_by=user.id))
    if res.rowcount != 1:
        raise NotFound("invitation invalid or expired")
    if role_of(s, user.id, inv.workspace_id):
        raise Conflict("already a member")
    s.add(Membership(workspace_id=inv.workspace_id, user_id=user.id, role=inv.role))
    audit(s, inv.workspace_id, user.id, "invitation.redeem", inv.id)
    w = s.get(Workspace, inv.workspace_id)
    return {"workspace_id": w.id, "workspace": w.name, "role": inv.role}


# ---------------- refs, branches ----------------
def get_branch(s, ws_id: str, name: str) -> Branch:
    b = s.scalar(select(Branch).where(Branch.workspace_id == ws_id, Branch.name == name))
    if not b:
        raise NotFound(f"branch {name!r} not found")
    return b


def get_commit(s, ws_id: str, commit_id: str) -> Commit:
    c = s.get(Commit, commit_id)
    if not c or c.workspace_id != ws_id:  # cross-workspace ids behave as missing
        raise NotFound("commit not found")
    return c


def resolve_ref(s, ws_id: str, ref: str) -> Commit:
    b = s.scalar(select(Branch).where(Branch.workspace_id == ws_id, Branch.name == ref))
    if b:
        return get_commit(s, ws_id, b.head_commit_id)
    return get_commit(s, ws_id, ref)


def create_branch(s, user: User, ws_id: str, name: str, from_ref: str) -> Branch:
    require_role(s, user, ws_id, "editor")
    if not BRANCH_RE.match(name) or ".." in name:
        raise ServiceError("invalid branch name")
    if s.scalar(select(Branch).where(Branch.workspace_id == ws_id, Branch.name == name)):
        raise Conflict("branch already exists")
    c = resolve_ref(s, ws_id, from_ref)
    b = Branch(workspace_id=ws_id, name=name, head_commit_id=c.id, creator_id=user.id)
    s.add(b)
    s.flush()
    audit(s, ws_id, user.id, "branch.create", name)
    return b


def branch_dict(s, b: Branch) -> dict:
    return {"name": b.name, "head": b.head_commit_id, "created_at": b.created_at.isoformat(),
            "updated_at": b.updated_at.isoformat(), "creator": s.get(User, b.creator_id).handle}


def list_branches(s, user: User, ws_id: str) -> list[dict]:
    require_role(s, user, ws_id, "viewer")
    bs = s.scalars(select(Branch).where(Branch.workspace_id == ws_id).order_by(Branch.name)).all()
    return [branch_dict(s, b) for b in bs]


def commit_dict(s, c: Commit, with_snapshot=False) -> dict:
    d = {"id": c.id, "parent": c.parent_id, "merge_parent": c.merge_parent_id,
         "author": s.get(User, c.author_id).handle, "message": c.message,
         "snapshot_hash": c.snapshot_hash, "created_at": c.created_at.isoformat()}
    if with_snapshot:
        d["snapshot"] = _snap(c)
    return d


def get_context(s, user: User, ws_id: str, ref: str) -> dict:
    require_role(s, user, ws_id, "viewer")
    c = resolve_ref(s, ws_id, ref)
    return {"ref": ref, "commit": commit_dict(s, c, with_snapshot=True)}


def commit_to_branch(s, user: User, ws_id: str, branch: str, expected_head: str, patch: dict | None,
                     snapshot: dict | None, message: str) -> dict:
    require_role(s, user, ws_id, "editor")
    if branch == MAIN:
        raise Forbidden("main is protected; advance it with an owner-approved merge request")
    b = get_branch(s, ws_id, branch)
    if (patch is None) == (snapshot is None):
        raise ServiceError("provide exactly one of patch or snapshot")
    head = get_commit(s, ws_id, b.head_commit_id)
    if b.head_commit_id != expected_head:
        raise Conflict(f"stale head: branch is at {b.head_commit_id}, expected {expected_head}")
    new = vs.normalize_snapshot(snapshot) if snapshot is not None else vs.apply_patch(_snap(head), patch)
    if vs.snapshot_hash(new) == head.snapshot_hash:
        return {"noop": True, "head": head.id, "commit": commit_dict(s, head)}
    c = _new_commit(s, ws_id, head.id, None, user.id, message, new)
    res = s.execute(update(Branch).where(Branch.id == b.id, Branch.head_commit_id == expected_head)
                    .values(head_commit_id=c.id, updated_at=now()))
    if res.rowcount != 1:
        raise Conflict("stale head: branch moved during commit")
    audit(s, ws_id, user.id, "commit.create", c.id)
    return {"noop": False, "head": c.id, "commit": commit_dict(s, c)}


def history(s, user: User, ws_id: str, ref: str, limit: int = 50) -> list[dict]:
    require_role(s, user, ws_id, "viewer")
    start = resolve_ref(s, ws_id, ref)
    seen, out, frontier = set(), [], [start]
    while frontier and len(out) < limit:
        frontier.sort(key=lambda c: c.seq, reverse=True)
        c = frontier.pop(0)
        if c.id in seen:
            continue
        seen.add(c.id)
        out.append(commit_dict(s, c))
        for pid in (c.parent_id, c.merge_parent_id):
            if pid and pid not in seen:
                frontier.append(s.get(Commit, pid))
    return out


def diff(s, user: User, ws_id: str, from_ref: str, to_ref: str) -> dict:
    require_role(s, user, ws_id, "viewer")
    a, b = resolve_ref(s, ws_id, from_ref), resolve_ref(s, ws_id, to_ref)
    d = mg.diff_snapshots(_snap(a), _snap(b))
    d.update({"from": a.id, "to": b.id})
    return d


def graph(s, user: User, ws_id: str) -> dict:
    require_role(s, user, ws_id, "viewer")
    cs = s.scalars(select(Commit).where(Commit.workspace_id == ws_id).order_by(Commit.seq)).all()
    bs = s.scalars(select(Branch).where(Branch.workspace_id == ws_id)).all()
    return {"commits": [commit_dict(s, c) | {"seq": c.seq} for c in cs],
            "branches": [{"name": b.name, "head": b.head_commit_id} for b in bs]}


def _parents_fn(s):
    cache: dict[str, list[str]] = {}

    def parents(cid: str) -> list[str]:
        if cid not in cache:
            c = s.get(Commit, cid)
            cache[cid] = [p for p in (c.parent_id, c.merge_parent_id) if p]
        return cache[cid]
    return parents


# ---------------- merge requests ----------------
def _mr_changes(s, mr: MergeRequest) -> dict:
    base, tgt, src = (_snap(s.get(Commit, i)) for i in (mr.base_id, mr.target_head_id, mr.source_head_id))
    r = mg.three_way(base, tgt, src)
    changed = [c["id"] for c in r["clean_changes"] + r["conflicts"] if c["type"] == "entry"]
    r["advisory_duplicates"] = mg.advisory_duplicates(src, changed)
    return r


def _default_review(r: dict) -> dict:
    return {"deselected": [], "resolutions": {}}


def mr_dict(s, mr: MergeRequest, detail=False) -> dict:
    # staleness is evaluated live against branch heads
    src = s.scalar(select(Branch).where(Branch.workspace_id == mr.workspace_id, Branch.name == mr.source_branch))
    tgt = s.scalar(select(Branch).where(Branch.workspace_id == mr.workspace_id, Branch.name == mr.target_branch))
    stale = mr.status == "stale" or (mr.status == "open" and (
        (src and src.head_commit_id != mr.source_head_id) or (tgt and tgt.head_commit_id != mr.target_head_id)))
    d = {"id": mr.id, "source": mr.source_branch, "target": mr.target_branch,
         "source_head": mr.source_head_id, "target_head": mr.target_head_id, "base": mr.base_id,
         "status": "stale" if stale else mr.status, "author": s.get(User, mr.author_id).handle,
         "merged_commit": mr.merged_commit_id, "created_at": mr.created_at.isoformat()}
    if detail:
        r = _mr_changes(s, mr)
        review = json.loads(mr.review_json)
        des = set(review["deselected"])
        for c in r["clean_changes"]:
            c["selected"] = f"{c['type']}:{c['id']}" not in des
        for c in r["conflicts"]:
            c["resolution"] = review["resolutions"].get(f"{c['type']}:{c['id']}")
        d.update(r)
        d["can_merge"] = d["status"] == "open" and all(c["resolution"] for c in r["conflicts"])
    return d


def open_merge_request(s, user: User, ws_id: str, source: str, target: str) -> dict:
    require_role(s, user, ws_id, "editor")
    if source == target:
        raise ServiceError("source and target must differ")
    sb, tb = get_branch(s, ws_id, source), get_branch(s, ws_id, target)
    try:
        base = mg.merge_base(sb.head_commit_id, tb.head_commit_id, _parents_fn(s))
    except mg.AmbiguousMergeBase as e:
        raise ServiceError(f"unsupported complex history: {e}") from e
    if base is None:
        raise ServiceError("branches share no common ancestor")
    if base == sb.head_commit_id:
        raise ServiceError("nothing to merge: source is already contained in target")
    mr = MergeRequest(workspace_id=ws_id, source_branch=source, target_branch=target,
                      source_head_id=sb.head_commit_id, target_head_id=tb.head_commit_id, base_id=base,
                      author_id=user.id, review_json=json.dumps({"deselected": [], "resolutions": {}}))
    s.add(mr)
    s.flush()
    audit(s, ws_id, user.id, "mr.open", mr.id)
    return mr_dict(s, mr, detail=True)


def get_mr(s, ws_id: str, mr_id: str) -> MergeRequest:
    mr = s.get(MergeRequest, mr_id)
    if not mr or mr.workspace_id != ws_id:
        raise NotFound("merge request not found")
    return mr


def list_mrs(s, user: User, ws_id: str) -> list[dict]:
    require_role(s, user, ws_id, "viewer")
    rows = s.scalars(select(MergeRequest).where(MergeRequest.workspace_id == ws_id)
                     .order_by(MergeRequest.created_at.desc())).all()
    return [mr_dict(s, m) for m in rows]


def show_mr(s, user: User, ws_id: str, mr_id: str) -> dict:
    require_role(s, user, ws_id, "viewer")
    return mr_dict(s, get_mr(s, ws_id, mr_id), detail=True)


def _validate_custom(kind: str, value):
    if kind == "entry":
        return vs.normalize_entry("custom", value) if isinstance(value, dict) else _bad("entry value must be an object")
    if not isinstance(value, str):
        _bad("file value must be a string")
    c = vs.normalize_text(value)
    if len(c.encode()) > vs.MAX_FILE_BYTES:
        raise vs.TooLarge("file too large")
    return c


def _bad(msg):
    raise ServiceError(msg)


def review_mr(s, user: User, ws_id: str, mr_id: str, selections: list[dict], resolutions: list[dict]) -> dict:
    require_role(s, user, ws_id, "editor")
    mr = get_mr(s, ws_id, mr_id)
    if mr_dict(s, mr)["status"] != "open":
        raise Conflict("merge request is not open (merged or stale)")
    r = _mr_changes(s, mr)
    clean = {f"{c['type']}:{c['id']}" for c in r["clean_changes"]}
    conf = {f"{c['type']}:{c['id']}": c for c in r["conflicts"]}
    review = json.loads(mr.review_json)
    des = set(review["deselected"])
    for sel in selections or []:
        k = f"{sel['type']}:{sel['id']}"
        if k not in clean:
            raise ServiceError(f"{k} is not a non-conflicting change")
        (des.discard if sel.get("selected", True) else des.add)(k)
    for res in resolutions or []:
        k = f"{res['type']}:{res['id']}"
        if k not in conf:
            raise ServiceError(f"{k} is not a conflict")
        choice = res.get("choice")
        if choice not in ("take_source", "keep_target", "custom"):
            raise ServiceError("choice must be take_source, keep_target or custom")
        rec = {"choice": choice}
        if choice == "custom":
            rec["value"] = _validate_custom(res["type"], res.get("value"))
        review["resolutions"][k] = rec
    review["deselected"] = sorted(des)
    mr.review_json = json.dumps(review)
    audit(s, ws_id, user.id, "mr.review", mr.id)
    return mr_dict(s, mr, detail=True)


def merge_mr(s, user: User, ws_id: str, mr_id: str) -> dict:
    mr = get_mr(s, ws_id, mr_id)
    role = require_role(s, user, ws_id, "editor")
    if mr.target_branch == MAIN and role != "owner":
        raise Forbidden("only owners may merge into main")
    if mr.status == "merged":
        raise Conflict(f"already merged as {mr.merged_commit_id}")
    sb = get_branch(s, ws_id, mr.source_branch)
    tb = get_branch(s, ws_id, mr.target_branch)
    if mr.status == "stale" or sb.head_commit_id != mr.source_head_id or tb.head_commit_id != mr.target_head_id:
        mr.status = "stale"
        s.commit()  # persist staleness even though we reject
        raise Conflict("merge request is stale: a branch moved; reopen and re-review")
    r = _mr_changes(s, mr)
    review = json.loads(mr.review_json)
    unresolved = [c["id"] for c in r["conflicts"] if f"{c['type']}:{c['id']}" not in review["resolutions"]]
    if unresolved:
        raise Conflict(f"unresolved conflicts: {unresolved}")
    selected = {(c["type"], c["id"]) for c in r["clean_changes"]
                if f"{c['type']}:{c['id']}" not in set(review["deselected"])}
    res = {tuple(k.split(":", 1)): v for k, v in review["resolutions"].items()}
    tgt_commit = get_commit(s, ws_id, mr.target_head_id)
    merged = mg.build_merged(_snap(tgt_commit), r["clean_changes"], r["conflicts"], selected, res)
    merged = vs.normalize_snapshot(merged)
    c = _new_commit(s, ws_id, mr.target_head_id, mr.source_head_id, user.id,
                    f"Merge {mr.source_branch} into {mr.target_branch}", merged)
    upd = s.execute(update(Branch).where(Branch.id == tb.id, Branch.head_commit_id == mr.target_head_id)
                    .values(head_commit_id=c.id, updated_at=now()))
    done = s.execute(update(MergeRequest).where(MergeRequest.id == mr.id, MergeRequest.status == "open")
                     .values(status="merged", merged_commit_id=c.id))
    if upd.rowcount != 1 or done.rowcount != 1:
        raise Conflict("merge raced with another update; nothing was changed")
    audit(s, ws_id, user.id, "mr.merge", mr.id)
    s.expire(mr)
    return mr_dict(s, mr)


# ---------------- multi-agent handoffs ----------------
AGENT_NAMES = ("claude", "codex", "gemini")
MAX_DEPTH = 2            # human=0 -> agent request=1 -> its sub-request=2; deeper is refused
MAX_PER_TASK = 6         # total handoffs per task
MAX_PROMPT = 8000


def set_autonomy(s, user: User, ws_id: str, enabled: bool) -> dict:
    require_role(s, user, ws_id, "owner")
    s.get(Workspace, ws_id).autonomy_enabled = bool(enabled)
    audit(s, ws_id, user.id, "autonomy.on" if enabled else "autonomy.off")
    return {"autonomy_enabled": bool(enabled)}


def handoff_dict(h: Handoff) -> dict:
    return {"id": h.id, "task_id": h.task_id, "parent_id": h.parent_id, "depth": h.depth,
            "from_agent": h.from_agent, "to_agent": h.to_agent, "prompt": h.prompt, "base_commit": h.base_commit_id,
            "branch": h.branch, "status": h.status, "exit_code": h.exit_code, "created_at": h.created_at.isoformat()}


def create_handoff(s, user: User, ws_id: str, *, from_agent: str, to_agent: str, prompt: str, task_id: str,
                   base_ref: str = "main", parent_id: str | None = None, human_initiated: bool = False) -> dict:
    """human_initiated=True (CLI fan-out run by the person) is approved by definition.

    Agent-initiated requests are 'approved' only if the owner enabled autonomy; otherwise 'pending'.
    """
    require_role(s, user, ws_id, "editor")
    if to_agent not in AGENT_NAMES or (from_agent not in AGENT_NAMES and from_agent != "human"):
        raise ServiceError(f"agents must be one of {AGENT_NAMES}")
    if not prompt.strip() or len(prompt) > MAX_PROMPT:
        raise ServiceError(f"prompt must be 1-{MAX_PROMPT} characters")
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,40}$", task_id):
        raise ServiceError("invalid task id")
    depth = 0
    if parent_id:
        parent = s.get(Handoff, parent_id)
        if not parent or parent.workspace_id != ws_id:
            raise NotFound("parent handoff not found")
        depth = parent.depth + 1
    elif not human_initiated:
        depth = 1
    if depth > MAX_DEPTH:
        raise Conflict(f"handoff depth limit ({MAX_DEPTH}) reached")
    n = s.scalar(select(func.count()).select_from(Handoff).where(Handoff.workspace_id == ws_id,
                                                                  Handoff.task_id == task_id)) or 0
    if n >= MAX_PER_TASK:
        raise Conflict(f"task {task_id!r} reached its limit of {MAX_PER_TASK} handoffs")
    base = resolve_ref(s, ws_id, base_ref)
    short = secrets.token_hex(3)
    branch = f"{task_id}-{to_agent}-{short}"
    s.add(Branch(workspace_id=ws_id, name=branch, head_commit_id=base.id, creator_id=user.id))
    w = s.get(Workspace, ws_id)
    status = "approved" if (human_initiated or w.autonomy_enabled) else "pending"
    h = Handoff(workspace_id=ws_id, task_id=task_id, parent_id=parent_id, depth=depth, from_agent=from_agent,
                to_agent=to_agent, prompt=prompt, base_commit_id=base.id, branch=branch, status=status,
                creator_id=user.id)
    s.add(h)
    s.flush()
    audit(s, ws_id, user.id, f"handoff.create.{status}", h.id)
    return handoff_dict(h)


def _get_handoff(s, user: User, ws_id: str, hid: str) -> Handoff:
    h = s.get(Handoff, hid)
    if not h or h.workspace_id != ws_id:
        raise NotFound("handoff not found")
    return h


def list_handoffs(s, user: User, ws_id: str, task_id: str | None = None) -> list[dict]:
    require_role(s, user, ws_id, "viewer")
    q = select(Handoff).where(Handoff.workspace_id == ws_id).order_by(Handoff.created_at)
    if task_id:
        q = q.where(Handoff.task_id == task_id)
    return [handoff_dict(h) for h in s.scalars(q)]


def decide_handoff(s, user: User, ws_id: str, hid: str, approve: bool) -> dict:
    role = require_role(s, user, ws_id, "editor")
    h = _get_handoff(s, user, ws_id, hid)
    if h.creator_id != user.id and role != "owner":
        raise Forbidden("only the requester or an owner can decide a handoff")
    if h.status != "pending":
        raise Conflict(f"handoff is {h.status}")
    h.status = "approved" if approve else "rejected"
    audit(s, ws_id, user.id, f"handoff.{h.status}", h.id)
    return handoff_dict(h)


def report_handoff(s, user: User, ws_id: str, hid: str, status: str, exit_code: int | None) -> dict:
    """Runner reports lifecycle. Only the creator may report; only approved handoffs may run."""
    require_role(s, user, ws_id, "editor")
    h = _get_handoff(s, user, ws_id, hid)
    if h.creator_id != user.id:
        raise Forbidden("only the requester's machine may run or report this handoff")
    allowed = {"approved": {"running"}, "running": {"done", "failed"}}
    if status not in allowed.get(h.status, set()):
        raise Conflict(f"cannot move handoff from {h.status} to {status}")
    h.status, h.exit_code = status, exit_code
    audit(s, ws_id, user.id, f"handoff.{status}", h.id)
    return handoff_dict(h)
