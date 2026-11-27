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


def build_nodegraph(g: dict, mrs: list[dict], handoffs: list[dict], wid: str) -> dict:
    """Layout for the full-screen node view: commits, handoffs and merge requests plus their edges."""
    base = build_graph(g)
    lane_y = {name: 60 + i * 90 for i, name in enumerate(base["lanes"])}
    by_id = {n["id"]: n for n in base["nodes"]}
    nodes, edges = [], []
    scale = 90 / 70  # widen the commit spacing used by the small graph
    for n in base["nodes"]:
        x, y = int((n["x"] - 40) * scale) + 80, 60 + n["lane"] * 90
        by_id[n["id"]]["nx"], by_id[n["id"]]["ny"] = x, y
        nodes.append({"id": "c:" + n["id"], "type": "commit", "x": x, "y": y, "label": n["short"],
                      "status": "merge" if n["merge"] else "commit", "agent": "",
                      "title": n["msg"], "url": f"/ui/{wid}/diff?a=main&b={n['id']}"})
    for c in g["commits"]:
        for key, kind in (("parent", "parent"), ("merge_parent", "merge")):
            if c[key] and c[key] in by_id and c["id"] in by_id:
                edges.append({"from": "c:" + c[key], "to": "c:" + c["id"], "kind": kind})
    head_of = {b["name"]: b["head"] for b in g["branches"]}
    for b in g["branches"]:
        h = by_id.get(b["head"])
        if h:
            nodes.append({"id": "b:" + b["name"], "type": "branch", "x": h["nx"], "y": h["ny"] - 30,
                          "label": b["name"], "status": "branch", "agent": "", "title": f"branch {b['name']}",
                          "url": f"/ui/{wid}/branch/{b['name']}"})
            edges.append({"from": "b:" + b["name"], "to": "c:" + b["head"], "kind": "ref"})
    for hf in handoffs:
        base_n = by_id.get(hf["base_commit"])
        if not base_n:
            continue
        lane = lane_y.get(hf["branch"], base_n["ny"] + 45)
        nodes.append({"id": "h:" + hf["id"], "type": "handoff", "x": base_n["nx"] + 55, "y": lane - 32,
                      "label": f"{hf['from_agent']}→{hf['to_agent']}", "status": hf["status"], "agent": hf["to_agent"],
                      "title": f"task {hf['task_id']} · depth {hf['depth']} · branch {hf['branch']}",
                      "url": f"/ui/{wid}/branch/{hf['branch']}"})
        edges.append({"from": "c:" + hf["base_commit"], "to": "h:" + hf["id"], "kind": "handoff"})
        if hf["parent_id"]:
            edges.append({"from": "h:" + hf["parent_id"], "to": "h:" + hf["id"], "kind": "request"})
    for m in mrs:
        s_n, t_n = by_id.get(m["source_head"]), by_id.get(m["target_head"])
        if not (s_n and t_n):
            continue
        nodes.append({"id": "m:" + m["id"], "type": "mr", "x": max(s_n["nx"], t_n["nx"]) + 50,
                      "y": (s_n["ny"] + t_n["ny"]) // 2, "label": f"MR {m['source']}→{m['target']}",
                      "status": m["status"], "agent": "", "title": f"merge request by {m['author']} ({m['status']})",
                      "url": f"/ui/{wid}/mr/{m['id']}"})
        edges.append({"from": "c:" + m["source_head"], "to": "m:" + m["id"], "kind": "mr"})
        edges.append({"from": "m:" + m["id"], "to": "c:" + m["target_head"], "kind": "mr"})
    ids = {n["id"] for n in nodes}
    edges = [e for e in edges if e["from"] in ids and e["to"] in ids]
    return {"nodes": nodes, "edges": edges, "lanes": [{"name": k, "y": v} for k, v in lane_y.items()], "head_of": head_of}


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

    @r.get("/ui/{ws}/graph", response_class=HTMLResponse)
    @authed
    def graph_page(request, s, user, ws: str):
        wid = svc.resolve_workspace(s, user, ws)
        data = build_nodegraph(svc.graph(s, user, wid), svc.list_mrs(s, user, wid), svc.list_handoffs(s, user, wid), wid)
        return page(request, "graph.html", wid=wid, info=svc.workspace_info(s, user, wid), data=data)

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
