import re

import httpx
import pytest

from contextgit.client import Client


def E(value, kind="decision", status="accepted"):
    return {"kind": kind, "title": "t", "value": value, "status": status, "provenance": {}}


def csrf_of(html):
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def login(server, token):
    c = httpx.Client(base_url=server.url, follow_redirects=False)
    page = c.get("/login")
    r = c.post("/login", data={"token": token, "csrf": csrf_of(page.text)})
    assert r.status_code == 303, r.text
    return c


@pytest.fixture()
def world(server):
    ta, tb, tc = server.user("alice"), server.user("bob"), server.user("carol")
    a, b = Client(server.url, ta), Client(server.url, tb)
    a.create_workspace("hack", {"entries": {"architecture.database": E("Undecided", status="proposed"),
                                            "project.goal": E("<script>alert(1)</script>", "fact")},
                                "files": {"requirements.md": "# Req <b>x</b>\n"}})
    wid = a.workspace("hack")["id"]
    b.redeem(a.invite("hack", "editor"))
    a.create_branch("hack", "backend", "main"); b.create_branch("hack", "perf", "main")
    h = lambda cl, n: next(x["head"] for x in cl.branches("hack") if x["name"] == n)
    a.commit("hack", "backend", h(a, "backend"), "pg", patch={"upsert_entries": {"architecture.database": E("PostgreSQL"), "architecture.auth": E("JWT")}})
    b.commit("hack", "perf", h(b, "perf"), "mongo", patch={"upsert_entries": {"architecture.database": E("MongoDB"), "architecture.cache": E("Redis")}})
    return dict(server=server, tokens=(ta, tb, tc), wid=wid, a=a, b=b)


def test_login_logout_and_redirects(world):
    s = world["server"]
    assert httpx.get(s.url + "/ui", follow_redirects=False).status_code == 303
    c = httpx.Client(base_url=s.url, follow_redirects=False)
    page = c.get("/login")
    assert c.post("/login", data={"token": "bad", "csrf": csrf_of(page.text)}).status_code == 401
    assert c.post("/login", data={"token": world["tokens"][0], "csrf": "forged"}).status_code == 403
    c = login(s, world["tokens"][0])
    ck = c.cookies.jar
    cookie = next(x for x in ck if x.name == "cg_session")
    assert "httponly" in str(cookie._rest).lower() or cookie.has_nonstandard_attr("HttpOnly")
    home = c.get("/ui")
    assert home.status_code == 200 and "hack" in home.text and world["tokens"][0] not in home.text
    assert c.post("/logout", data={"csrf": "wrong"}).status_code == 403
    assert c.post("/logout", data={"csrf": csrf_of(home.text)}).status_code == 303
    assert c.get("/ui").status_code == 303


def test_xss_escaped_and_nonmember_hidden(world):
    s, wid = world["server"], world["wid"]
    c = login(s, world["tokens"][0])
    html = c.get(f"/ui/{wid}/branch/main").text
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    assert "<b>x</b>" not in html
    d = login(s, world["tokens"][2])  # carol, not a member
    assert d.get(f"/ui/{wid}").status_code == 404
    assert d.get(f"/ui/{wid}/branch/main").status_code == 404


def test_graph_diff_and_mr_review_flow(world):
    s, wid, a = world["server"], world["wid"], world["a"]
    ca, cb = login(s, world["tokens"][0]), login(s, world["tokens"][1])
    ov = ca.get(f"/ui/{wid}")
    assert ov.status_code == 200 and "<svg" in ov.text and "backend" in ov.text and "perf" in ov.text
    diff = ca.get(f"/ui/{wid}/diff", params={"a": "main", "b": "backend"}).text
    assert "modified" in diff and "architecture.auth" in diff and "added" in diff

    # alice's MR merges via the dashboard (owner)
    tok = csrf_of(ov.text)
    r = ca.post(f"/ui/{wid}/mr", data={"source": "backend", "target": "main", "csrf": tok})
    assert r.status_code == 303
    mr1 = a.mrs("hack")[0]["id"]
    # non-owner editor cannot merge main; CSRF enforced
    bov = cb.get(f"/ui/{wid}")
    assert cb.post(f"/ui/{wid}/mr/{mr1}/merge", data={"csrf": csrf_of(bov.text)}).status_code == 403
    assert ca.post(f"/ui/{wid}/mr/{mr1}/merge", data={"csrf": "nope"}).status_code == 403
    assert ca.post(f"/ui/{wid}/mr/{mr1}/merge", data={"csrf": tok}).status_code == 303
    assert ca.post(f"/ui/{wid}/mr/{mr1}/merge", data={"csrf": tok}).status_code == 409  # no duplicate merge

    # bob's MR conflicts; merge disabled until resolved
    cb.post(f"/ui/{wid}/mr", data={"source": "perf", "target": "main", "csrf": csrf_of(bov.text)})
    mr2 = next(m["id"] for m in a.mrs("hack") if m["source"] == "perf")
    page = ca.get(f"/ui/{wid}/mr/{mr2}").text
    assert "CONFLICT" in page.upper() and "disabled" in page and "Resolve every conflict" in page
    assert ca.post(f"/ui/{wid}/mr/{mr2}/merge", data={"csrf": tok}).status_code == 409
    key = "res:entry:architecture.database"
    # deselect the cache change, keep PostgreSQL
    r = ca.post(f"/ui/{wid}/mr/{mr2}/review", data={"csrf": tok, key: "keep_target"})
    assert r.status_code == 303
    assert a.mr("hack", mr2)["can_merge"] is True
    assert a.mr("hack", mr2)["clean_changes"][0]["selected"] is False  # unchecked box = excluded
    assert ca.post(f"/ui/{wid}/mr/{mr2}/merge", data={"csrf": tok}).status_code == 303
    ents = a.context("hack", "main")["commit"]["snapshot"]["entries"]
    assert ents["architecture.database"]["value"] == "PostgreSQL" and "architecture.cache" not in ents
    assert "architecture.auth" in ents


def test_node_graph_page(world):
    s, wid, a = world["server"], world["wid"], world["a"]
    a.set_autonomy("hack", True)
    h = a.create_handoff("hack", from_agent="claude", to_agent="codex", task_id="t1",
                         prompt="</script><script>alert(1)</script>")
    mr = a.open_mr("hack", "backend", "main")
    ca = login(s, world["tokens"][0])
    html = ca.get(f"/ui/{wid}/graph")
    assert html.status_code == 200
    body = html.text
    assert "</script><script>alert(1)" not in body and 'id="graph-data"' in body
    import json as _j
    raw = body.split('id="graph-data" type="application/json">')[1].split("</script>")[0]
    data = _j.loads(raw.replace("\\u003c", "<").replace("\\u003e", ">").replace("\\u0026", "&"))
    types = {n["type"] for n in data["nodes"]}
    assert {"commit", "branch", "handoff", "mr"} <= types
    assert any(n["id"] == "h:" + h["id"] for n in data["nodes"]) and any(n["id"] == "m:" + mr["id"] for n in data["nodes"])
    ids = {n["id"] for n in data["nodes"]}
    assert all(e["from"] in ids and e["to"] in ids for e in data["edges"])
    assert httpx.get(s.url + "/static/graph.js").status_code == 200
    assert login(s, world["tokens"][2]).get(f"/ui/{wid}/graph").status_code == 404  # non-member
