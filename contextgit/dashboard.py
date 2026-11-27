"""Server-rendered dashboard. Same service layer as the API; roles enforced server-side."""
from __future__ import annotations

import hmac
import json
import secrets
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from . import service as svc
from .render import render_context

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=str(HERE / "templates"))  # autoescape on for .html
COOKIE, LOGIN_COOKIE = "cg_session", "cg_login"


def build_graph(g: dict) -> dict:
    """Assign commits to lanes (main first) and compute SVG coordinates."""
    commits = {c["id"]: c for c in g["commits"]}
    lane_of: dict[str, int] = {}
    names = sorted((b["name"] for b in g["branches"]), key=lambda n: (n != "main", n))
    heads = {b["name"]: b["head"] for b in g["branches"]}
    for lane, name in enumerate(names):
        cur = heads[name]
        while cur and cur not in lane_of:
            lane_of[cur] = lane
            cur = commits[cur]["parent"]
    for cid in commits:
        lane_of.setdefault(cid, 0)
    order = sorted(commits.values(), key=lambda c: c["seq"])
    pos = {c["id"]: (40 + i * 70, 30 + lane_of[c["id"]] * 46) for i, c in enumerate(order)}
    nodes = [{"id": c["id"], "short": c["id"][:7], "x": pos[c["id"]][0], "y": pos[c["id"]][1],
              "msg": c["message"], "merge": bool(c["merge_parent"]), "lane": lane_of[c["id"]]} for c in order]
    edges = []
    for c in order:
        for key, kind in (("parent", "first"), ("merge_parent", "merge")):
            if c[key]:
                (x1, y1), (x2, y2) = pos[c[key]], pos[c["id"]]
                edges.append({"x1": x1, "y1": y1, "x2": x2, "y2": y2, "kind": kind})
    labels = [{"name": n, "x": pos[heads[n]][0], "y": pos[heads[n]][1] - 14} for n in names]
    return {"nodes": nodes, "edges": edges, "labels": labels, "width": 80 + len(order) * 70,
            "height": 50 + max(lane_of.values(), default=0) * 46 + 30, "lanes": names}


def make_router(app) -> APIRouter:
    r = APIRouter()
    factory = app.state.factory

    def secure() -> bool:
        return app.state.secure_cookies

    def page(request, template, status=200, **ctx):
        ctx.setdefault("csrf", getattr(request.state, "csrf", ""))
        ctx.setdefault("user", getattr(request.state, "handle", None))
        return templates.TemplateResponse(request, template, ctx, status_code=status)

    def session_ctx(request: Request):
        """Return (db, user, websession) or None when unauthenticated."""
        s = factory()
        ws = svc.get_web_session(s, request.cookies.get(COOKIE))
        if not ws:
            s.close()
            return None
        user = s.get(svc.User, ws.user_id)
        request.state.csrf, request.state.handle = ws.csrf_token, user.handle
        return s, user, ws

    def guard(request: Request, form_csrf: str | None = None):
        c = session_ctx(request)
        if c is None:
            return None
        if form_csrf is not None and not hmac.compare_digest(form_csrf, c[2].csrf_token):
            c[0].close()
            raise svc.Forbidden("invalid CSRF token")
        return c

    @app.exception_handler(svc.Forbidden)
    async def _forbidden(request: Request, e):
        if request.url.path.startswith(("/ui", "/login", "/logout")):
            return page(request, "error.html", 403, message=str(e))
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": str(e)}, status_code=403)

    @r.get("/", response_class=HTMLResponse)
    def home(request: Request):
        return RedirectResponse("/ui", 303)

    @r.get("/login", response_class=HTMLResponse)
    def login_form(request: Request):
        tok = secrets.token_urlsafe(16)
        resp = page(request, "login.html", csrf=tok, error=None)
        resp.set_cookie(LOGIN_COOKIE, tok, httponly=True, samesite="strict", secure=secure(), max_age=600)
        return resp

    @r.post("/login")
    def login(request: Request, token: str = Form(...), csrf: str = Form(...)):
        if not hmac.compare_digest(csrf, request.cookies.get(LOGIN_COOKIE, "")):
            raise svc.Forbidden("invalid CSRF token")
        s = factory()
        try:
            try:
                user = svc.authenticate(s, token.strip())
            except svc.Unauthorized:
                return page(request, "login.html", 401, csrf=csrf, error="Invalid token")
            raw, _ = svc.create_web_session(s, user)
            s.commit()
        finally:
            s.close()
        resp = RedirectResponse("/ui", 303)
        resp.set_cookie(COOKIE, raw, httponly=True, samesite="lax", secure=secure(), max_age=8 * 3600)
        resp.delete_cookie(LOGIN_COOKIE)
        return resp

    @r.post("/logout")
    def logout(request: Request, csrf: str = Form(...)):
        c = guard(request, csrf)
        resp = RedirectResponse("/login", 303)
        if c:
            svc.delete_web_session(c[0], request.cookies.get(COOKIE))
            c[0].commit()
            c[0].close()
        resp.delete_cookie(COOKIE)
        return resp

    def authed(fn):
        from functools import wraps

        @wraps(fn)
        def inner(request: Request, *a, **k):
            c = guard(request, k.get("csrf"))
            if c is None:
                return RedirectResponse("/login", 303)
            s, user, _ = c
            try:
                try:
                    out = fn(request, s, user, *a, **{x: y for x, y in k.items() if x != "csrf"})
                except svc.ServiceError as e:
                    s.rollback()
                    return page(request, "error.html", e.status, message=str(e))
                s.commit()
                return out
            finally:
                s.close()
        import inspect
        params = [p.replace(annotation=Request) if p.name == "request" else p
                  for p in inspect.signature(fn).parameters.values() if p.name not in ("s", "user")]
        inner.__signature__ = inspect.Signature(params)
        return inner

    @r.get("/ui", response_class=HTMLResponse)
    @authed
    def workspaces(request, s, user):
        return page(request, "workspaces.html", workspaces=svc.list_workspaces(s, user))

    @r.post("/ui/workspaces")
    @authed
    def create_ws(request, s, user, name: str = Form(...), csrf: str = Form(...)):
        w = svc.create_workspace(s, user, name, None)
        return RedirectResponse(f"/ui/{w.id}", 303)

    @r.post("/ui/join")
    @authed
    def join(request, s, user, code: str = Form(...), csrf: str = Form(...)):
        res = svc.redeem_invitation(s, user, code.strip())
        return RedirectResponse(f"/ui/{res['workspace_id']}", 303)

    @r.get("/ui/{ws}", response_class=HTMLResponse)
    @authed
    def overview(request, s, user, ws: str):
        wid = svc.resolve_workspace(s, user, ws)
        return page(request, "overview.html", info=svc.workspace_info(s, user, wid), wid=wid,
                    branches=svc.list_branches(s, user, wid), mrs=svc.list_mrs(s, user, wid),
                    graph=build_graph(svc.graph(s, user, wid)), history=svc.history(s, user, wid, "main", 15))

    @r.get("/ui/{ws}/branch/{name:path}", response_class=HTMLResponse)
    @authed
    def branch_view(request, s, user, ws: str, name: str):
        wid = svc.resolve_workspace(s, user, ws)
        ctx = svc.get_context(s, user, wid, name)["commit"]
        return page(request, "branch.html", wid=wid, name=name, commit=ctx, snap=ctx["snapshot"],
                    branches=svc.list_branches(s, user, wid), history=svc.history(s, user, wid, name, 20),
                    copyable=render_context(ws, name, ctx))

    @r.get("/ui/{ws}/diff", response_class=HTMLResponse)
    @authed
    def diff_view(request, s, user, ws: str, a: str = "main", b: str = "main"):
        wid = svc.resolve_workspace(s, user, ws)
        return page(request, "diff.html", wid=wid, a=a, b=b, d=svc.diff(s, user, wid, a, b),
                    branches=svc.list_branches(s, user, wid))

    @r.get("/ui/{ws}/mr/{mr_id}", response_class=HTMLResponse)
    @authed
    def mr_view(request, s, user, ws: str, mr_id: str):
        wid = svc.resolve_workspace(s, user, ws)
        mr = svc.show_mr(s, user, wid, mr_id)
        return page(request, "mr.html", wid=wid, mr=mr, role=svc.role_of(s, user.id, wid),
                    pretty=lambda v: json.dumps(v, indent=1, sort_keys=True) if isinstance(v, dict) else v)

    @r.post("/ui/{ws}/mr")
    @authed
    def mr_open(request, s, user, ws: str, source: str = Form(...), target: str = Form("main"), csrf: str = Form(...)):
        wid = svc.resolve_workspace(s, user, ws)
        mr = svc.open_merge_request(s, user, wid, source, target)
        return RedirectResponse(f"/ui/{wid}/mr/{mr['id']}", 303)


    @r.post("/ui/{ws}/mr/{mr_id}/review")
    async def mr_review(request: Request, ws: str, mr_id: str):
        form = await request.form()
        c = guard(request, str(form.get("csrf", "")))
        if c is None:
            return RedirectResponse("/login", 303)
        s, user, _ = c
        try:
            wid = svc.resolve_workspace(s, user, ws)
            mr = svc.show_mr(s, user, wid, mr_id)
            sels = [{"type": ch["type"], "id": ch["id"], "selected": f"sel:{ch['type']}:{ch['id']}" in form}
                    for ch in mr["clean_changes"]]
            ress = []
            for cf in mr["conflicts"]:
                choice = form.get(f"res:{cf['type']}:{cf['id']}")
                if not choice:
                    continue
                item = {"type": cf["type"], "id": cf["id"], "choice": choice}
                if choice == "custom":
                    raw = str(form.get(f"custom:{cf['type']}:{cf['id']}", ""))
                    item["value"] = json.loads(raw) if cf["type"] == "entry" else raw
                ress.append(item)
            svc.review_mr(s, user, wid, mr_id, sels, ress)
            s.commit()
        except (svc.ServiceError, ValueError) as e:
            s.rollback()
            return page(request, "error.html", getattr(e, "status", 400), message=str(e))
        finally:
            s.close()
        return RedirectResponse(f"/ui/{wid}/mr/{mr_id}", 303)

    @r.post("/ui/{ws}/mr/{mr_id}/merge")
    @authed
    def mr_merge(request, s, user, ws: str, mr_id: str, csrf: str = Form(...)):
        wid = svc.resolve_workspace(s, user, ws)
        svc.merge_mr(s, user, wid, mr_id)
        return RedirectResponse(f"/ui/{wid}/mr/{mr_id}", 303)

    @r.post("/ui/{ws}/invite")
    @authed
    def invite(request, s, user, ws: str, role: str = Form("editor"), csrf: str = Form(...)):
        wid = svc.resolve_workspace(s, user, ws)
        code = svc.create_invitation(s, user, wid, role)
        return page(request, "invite.html", wid=wid, code=code)

    return r
