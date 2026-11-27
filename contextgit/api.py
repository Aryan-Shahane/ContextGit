"""FastAPI app. Actor always comes from the bearer token, never from request JSON."""
from __future__ import annotations

import os
from typing import Any

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from . import service as svc
from . import versioning as vs
from .db import init_db, make_engine, make_session_factory

MAX_BODY = int(os.environ.get("CONTEXTGIT_MAX_BODY", 2 * 1024 * 1024))


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class WorkspaceIn(Strict):
    name: str
    snapshot: dict | None = None


class InviteIn(Strict):
    role: str = "editor"


class RedeemIn(Strict):
    code: str


class BranchIn(Strict):
    name: str
    from_ref: str = "main"


class CommitIn(Strict):
    expected_head: str
    message: str
    patch: dict | None = None
    snapshot: dict | None = None


class MRIn(Strict):
    source: str
    target: str = "main"


class ReviewIn(Strict):
    selections: list[dict[str, Any]] = []
    resolutions: list[dict[str, Any]] = []


class AutonomyIn(Strict):
    enabled: bool


class HandoffIn(Strict):
    from_agent: str = "human"
    to_agent: str
    prompt: str
    task_id: str
    base_ref: str = "main"
    parent_id: str | None = None
    human_initiated: bool = False


class HandoffReport(Strict):
    status: str
    exit_code: int | None = None


def create_app(db_path: str | None = None, *, secure_cookies: bool = False) -> FastAPI:
    engine = make_engine(db_path)
    init_db(engine)
    factory = make_session_factory(engine)
    app = FastAPI(title="ContextGit", version="0.1.0")
    app.state.factory = factory
    app.state.engine = engine
    app.state.secure_cookies = secure_cookies

    @app.middleware("http")
    async def limit_body(request: Request, call_next):
        cl = request.headers.get("content-length")
        if cl and cl.isdigit() and int(cl) > MAX_BODY:
            return JSONResponse({"detail": "payload too large"}, status_code=413)
        return await call_next(request)

    @app.exception_handler(svc.ServiceError)
    async def _svc_err(_r, e: svc.ServiceError):
        return JSONResponse({"detail": str(e)}, status_code=e.status)

    @app.exception_handler(vs.TooLarge)
    async def _too_large(_r, e):
        return JSONResponse({"detail": str(e)}, status_code=413)

    @app.exception_handler(vs.ValidationError)
    async def _val(_r, e):
        return JSONResponse({"detail": str(e)}, status_code=400)

    def db():
        s = factory()
        try:
            yield s
            s.commit()
        except BaseException:
            s.rollback()
            raise
        finally:
            s.close()

    def current_user(authorization: str | None = Header(default=None), s=Depends(db)):
        if not authorization or not authorization.lower().startswith("bearer "):
            raise svc.Unauthorized("missing bearer token")
        return svc.authenticate(s, authorization[7:].strip())

    def ws_of(workspace: str, user=Depends(current_user), s=Depends(db)) -> str:
        return svc.resolve_workspace(s, user, workspace)

    from fastapi.staticfiles import StaticFiles

    from .dashboard import make_router
    app.mount("/static", StaticFiles(directory=str(__import__("pathlib").Path(__file__).parent / "static")), name="static")
    app.include_router(make_router(app))

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.get("/me")
    def me(user=Depends(current_user)):
        return {"id": user.id, "handle": user.handle}

    @app.post("/workspaces", status_code=201)
    def create_ws(body: WorkspaceIn, user=Depends(current_user), s=Depends(db)):
        w = svc.create_workspace(s, user, body.name, body.snapshot)
        return {"id": w.id, "name": w.name}

    @app.get("/workspaces")
    def list_ws(user=Depends(current_user), s=Depends(db)):
        return svc.list_workspaces(s, user)

    @app.get("/workspaces/{workspace}")
    def get_ws(workspace: str, user=Depends(current_user), s=Depends(db)):
        return svc.workspace_info(s, user, workspace)

    @app.post("/workspaces/{workspace}/invitations", status_code=201)
    def invite(body: InviteIn, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return {"code": svc.create_invitation(s, user, ws, body.role)}

    @app.post("/invitations/redeem")
    def redeem(body: RedeemIn, user=Depends(current_user), s=Depends(db)):
        return svc.redeem_invitation(s, user, body.code)

    @app.get("/workspaces/{workspace}/branches")
    def branches(ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.list_branches(s, user, ws)

    @app.post("/workspaces/{workspace}/branches", status_code=201)
    def new_branch(body: BranchIn, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.branch_dict(s, svc.create_branch(s, user, ws, body.name, body.from_ref))

    @app.get("/workspaces/{workspace}/branches/{name:path}/context")
    def context(name: str, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.get_context(s, user, ws, name)

    @app.get("/workspaces/{workspace}/commits/{commit_id}")
    def commit_get(commit_id: str, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        svc.require_role(s, user, ws, "viewer")
        return svc.commit_dict(s, svc.get_commit(s, ws, commit_id), with_snapshot=True)

    @app.get("/workspaces/{workspace}/history")
    def hist(ref: str = "main", limit: int = 50, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.history(s, user, ws, ref, min(max(limit, 1), 500))

    @app.get("/workspaces/{workspace}/graph")
    def graph(ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.graph(s, user, ws)

    @app.post("/workspaces/{workspace}/branches/{name:path}/commits", status_code=201)
    def commit(name: str, body: CommitIn, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.commit_to_branch(s, user, ws, name, body.expected_head, body.patch, body.snapshot, body.message)

    @app.get("/workspaces/{workspace}/diff")
    def diff(from_ref: str, to_ref: str, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.diff(s, user, ws, from_ref, to_ref)

    @app.post("/workspaces/{workspace}/merge-requests", status_code=201)
    def mr_open(body: MRIn, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.open_merge_request(s, user, ws, body.source, body.target)

    @app.get("/workspaces/{workspace}/merge-requests")
    def mr_list(ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.list_mrs(s, user, ws)

    @app.get("/workspaces/{workspace}/merge-requests/{mr_id}")
    def mr_get(mr_id: str, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.show_mr(s, user, ws, mr_id)

    @app.post("/workspaces/{workspace}/merge-requests/{mr_id}/review")
    def mr_review(mr_id: str, body: ReviewIn, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.review_mr(s, user, ws, mr_id, body.selections, body.resolutions)

    @app.post("/workspaces/{workspace}/merge-requests/{mr_id}/merge")
    def mr_merge(mr_id: str, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.merge_mr(s, user, ws, mr_id)

    @app.post("/workspaces/{workspace}/autonomy")
    def autonomy(body: AutonomyIn, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.set_autonomy(s, user, ws, body.enabled)

    @app.post("/workspaces/{workspace}/handoffs", status_code=201)
    def handoff_new(body: HandoffIn, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.create_handoff(s, user, ws, from_agent=body.from_agent, to_agent=body.to_agent, prompt=body.prompt,
                                  task_id=body.task_id, base_ref=body.base_ref, parent_id=body.parent_id,
                                  human_initiated=body.human_initiated)

    @app.get("/workspaces/{workspace}/handoffs")
    def handoff_list(task_id: str | None = None, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.list_handoffs(s, user, ws, task_id)

    @app.post("/workspaces/{workspace}/handoffs/{hid}/approve")
    def handoff_approve(hid: str, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.decide_handoff(s, user, ws, hid, True)

    @app.post("/workspaces/{workspace}/handoffs/{hid}/reject")
    def handoff_reject(hid: str, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.decide_handoff(s, user, ws, hid, False)

    @app.post("/workspaces/{workspace}/handoffs/{hid}/report")
    def handoff_report(hid: str, body: HandoffReport, ws=Depends(ws_of), user=Depends(current_user), s=Depends(db)):
        return svc.report_handoff(s, user, ws, hid, body.status, body.exit_code)

    return app
