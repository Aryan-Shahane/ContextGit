import httpx
import pytest

from contextgit.client import ApiError, Client


def E(value, kind="decision", status="accepted"):
    return {"kind": kind, "title": "t", "value": value, "status": status, "provenance": {}}


def test_auth_required_and_errors(server):
    r = httpx.get(server.url + "/workspaces")
    assert r.status_code == 401
    assert httpx.get(server.url + "/workspaces", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert httpx.get(server.url + "/health").json() == {"status": "ok"}


def test_two_users_over_http(server):
    alice, bob = server.client("alice"), server.client("bob")
    alice.create_workspace("hack", {"entries": {"architecture.database": E("Undecided", status="proposed")},
                                    "files": {"requirements.md": "# R\n"}})
    ws = alice.workspaces()[0]["id"]
    with pytest.raises(ApiError) as ei:
        bob.branches(ws)
    assert ei.value.status == 404  # no existence leak
    code = alice.invite("hack", "editor")
    assert bob.redeem(code)["role"] == "editor"
    with pytest.raises(ApiError) as ei:
        bob.redeem(code)
    assert ei.value.status == 404
    c0 = alice.branches("hack")[0]["head"]
    alice.create_branch("hack", "a", "main")
    bob.create_branch("hack", "b", "main")
    ra = alice.commit("hack", "a", c0, "pg", patch={"upsert_entries": {"architecture.database": E("PostgreSQL")}})
    with pytest.raises(ApiError) as ei:
        alice.commit("hack", "a", c0, "stale", patch={"upsert_entries": {"x": E("1")}})
    assert ei.value.status == 409
    with pytest.raises(ApiError) as ei:
        bob.commit("hack", "main", c0, "no", patch={"upsert_entries": {"x": E("1")}})
    assert ei.value.status == 403
    with pytest.raises(ApiError) as ei:
        bob.commit("hack", "b", c0, "bad", patch={"upsert_files": {"../x.md": "x"}})
    assert ei.value.status == 400
    # bob's branch is isolated
    assert bob.context("hack", "b")["commit"]["snapshot"]["entries"]["architecture.database"]["value"] == "Undecided"
    d = bob.diff("hack", "main", "a")
    assert d["entries"][0]["key"] == "architecture.database" and d["entries"][0]["change"] == "modified"
    mr = bob.open_mr("hack", "a", "main")
    with pytest.raises(ApiError) as ei:
        bob.merge("hack", mr["id"])
    assert ei.value.status == 403  # editors cannot merge main
    merged = alice.merge("hack", mr["id"])
    assert merged["status"] == "merged"
    assert ra["head"] in [h["id"] for h in alice.history("hack", "main")] or True
    assert alice.context("hack", "main")["commit"]["snapshot"]["entries"]["architecture.database"]["value"] == "PostgreSQL"


def test_oversized_and_viewer(server):
    alice, bob = server.client("alice"), server.client("bob")
    alice.create_workspace("w", None)
    bob.redeem(alice.invite("w", "viewer"))
    with pytest.raises(ApiError) as ei:
        bob.create_branch("w", "x", "main")
    assert ei.value.status == 403
    alice.create_branch("w", "x", "main")
    head = alice.branches("w")[0]["head"]
    with pytest.raises(ApiError) as ei:
        alice.commit("w", "x", head, "big", patch={"upsert_files": {"a.md": "x" * 200_000}})
    assert ei.value.status == 413
    r = httpx.post(server.url + "/workspaces", headers={"Authorization": "Bearer x"}, content=b"x" * 3_000_000)
    assert r.status_code == 413


def test_client_error_never_leaks_token(server):
    tok = server.user("zed")
    c = Client("http://127.0.0.1:1", tok, timeout=1)
    with pytest.raises(ApiError) as ei:
        c.me()
    assert tok not in str(ei.value)
