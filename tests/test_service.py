import threading

import pytest

from contextgit import service as svc
from contextgit.db import init_db, make_engine, make_session_factory, transaction


def E(value, kind="decision", status="accepted"):
    return {"kind": kind, "title": "t", "value": value, "status": status, "provenance": {}}


@pytest.fixture()
def F(tmp_path):
    eng = make_engine(str(tmp_path / "t.db"))
    init_db(eng)
    return make_session_factory(eng)


def setup_hackathon(F):
    with transaction(F) as s:
        alice, ta = svc.create_user(s, "alice")
        bob, tb = svc.create_user(s, "bob")
        carol, _ = svc.create_user(s, "carol")
        ids = (alice.id, bob.id, carol.id)
    with transaction(F) as s:
        a = s.get(svc.User, ids[0])
        w = svc.create_workspace(s, a, "hackathon", {
            "entries": {"project.goal": E("Build app", "fact"), "architecture.database": E("Undecided", "decision", "proposed")},
            "files": {"requirements.md": "# Req\n"}})
        wid = w.id
        code = svc.create_invitation(s, a, wid, "editor")
    with transaction(F) as s:
        svc.redeem_invitation(s, s.get(svc.User, ids[1]), code)
    return ids, wid, code


def test_full_hackathon_flow(F):
    (aid, bid, cid), wid, code = setup_hackathon(F)
    with transaction(F) as s:
        a, b = s.get(svc.User, aid), s.get(svc.User, bid)
        c0 = svc.get_branch(s, wid, "main").head_commit_id
        svc.create_branch(s, a, wid, "backend-experiment", "main")
        svc.create_branch(s, b, wid, "performance-experiment", "main")
        ra = svc.commit_to_branch(s, a, wid, "backend-experiment", c0, {"upsert_entries": {
            "architecture.auth": E("JWT"), "architecture.database": E("PostgreSQL")}}, None, "auth+pg")
        rb = svc.commit_to_branch(s, b, wid, "performance-experiment", c0, {"upsert_entries": {
            "architecture.cache": E("Redis"), "architecture.database": E("MongoDB")}}, None, "cache+mongo")
        assert svc.get_branch(s, wid, "main").head_commit_id == c0
        # Bob (editor) cannot merge into main; MR 1 from Alice
        mr1 = svc.open_merge_request(s, a, wid, "backend-experiment", "main")
        assert mr1["base"] == c0 and not mr1["conflicts"]
        with pytest.raises(svc.Forbidden):
            svc.merge_mr(s, a, wid, mr1["id"]) if False else svc.merge_mr(s, b, wid, mr1["id"])
        m1 = svc.merge_mr(s, a, wid, mr1["id"])
        assert m1["status"] == "merged"
        # second merge retry cannot duplicate
        with pytest.raises(svc.Conflict):
            svc.merge_mr(s, a, wid, mr1["id"])
        ctx = svc.get_context(s, a, wid, "main")["commit"]["snapshot"]["entries"]
        assert ctx["architecture.database"]["value"] == "PostgreSQL" and "architecture.cache" not in ctx
        # MR 2: Bob, conflict on database
        mr2 = svc.open_merge_request(s, b, wid, "performance-experiment", "main")
        assert mr2["base"] == c0
        assert [c["id"] for c in mr2["conflicts"]] == ["architecture.database"]
        assert not mr2["can_merge"]
        with pytest.raises(svc.Conflict):
            svc.merge_mr(s, a, wid, mr2["id"])  # unresolved
        svc.review_mr(s, b, wid, mr2["id"], [], [{"type": "entry", "id": "architecture.database", "choice": "keep_target"}])
        m2 = svc.merge_mr(s, a, wid, mr2["id"])
        final = svc.get_context(s, a, wid, "main")["commit"]
        e = final["snapshot"]["entries"]
        assert e["architecture.database"]["value"] == "PostgreSQL"
        assert {"architecture.auth", "architecture.cache"} <= set(e)
        assert final["commit"]["merge_parent"] == rb["head"] if "commit" in final else final["merge_parent"] == rb["head"]
        # Bob's historical snapshot still MongoDB
        bs = svc.get_context(s, b, wid, "performance-experiment")["commit"]["snapshot"]["entries"]
        assert bs["architecture.database"]["value"] == "MongoDB"
        hist = svc.history(s, a, wid, "main")
        assert any(h["merge_parent"] for h in hist)


def test_main_protected_and_roles(F):
    (aid, bid, cid), wid, _ = setup_hackathon(F)
    with transaction(F) as s:
        a, b, c = (s.get(svc.User, i) for i in (aid, bid, cid))
        head = svc.get_branch(s, wid, "main").head_commit_id
        with pytest.raises(svc.Forbidden):
            svc.commit_to_branch(s, a, wid, "main", head, {"upsert_entries": {"x": E("1")}}, None, "m")
        with pytest.raises(svc.NotFound):  # non-member cannot see workspace
            svc.list_branches(s, c, wid)
        with pytest.raises(svc.Forbidden):
            svc.create_invitation(s, b, wid, "editor")


def test_invitation_single_use_and_expiry(F):
    (aid, bid, cid), wid, code = setup_hackathon(F)
    with transaction(F) as s:
        with pytest.raises(svc.NotFound):
            svc.redeem_invitation(s, s.get(svc.User, cid), code)  # already used
        a = s.get(svc.User, aid)
        c2 = svc.create_invitation(s, a, wid, "viewer", ttl_hours=-1)
        with pytest.raises(svc.NotFound):
            svc.redeem_invitation(s, s.get(svc.User, cid), c2)


def test_stale_commit_and_stale_mr(F):
    (aid, bid, _), wid, _ = setup_hackathon(F)
    with transaction(F) as s:
        a = s.get(svc.User, aid)
        c0 = svc.get_branch(s, wid, "main").head_commit_id
        svc.create_branch(s, a, wid, "x", "main")
        r1 = svc.commit_to_branch(s, a, wid, "x", c0, {"upsert_entries": {"k": E("1")}}, None, "one")
        with pytest.raises(svc.Conflict):
            svc.commit_to_branch(s, a, wid, "x", c0, {"upsert_entries": {"k": E("2")}}, None, "two")
        noop = svc.commit_to_branch(s, a, wid, "x", r1["head"], {"upsert_entries": {"k": E("1")}}, None, "same")
        assert noop["noop"] is True
        mr = svc.open_merge_request(s, a, wid, "x", "main")
        svc.commit_to_branch(s, a, wid, "x", r1["head"], {"upsert_entries": {"k": E("3")}}, None, "three")
        assert svc.show_mr(s, a, wid, mr["id"])["status"] == "stale"
        with pytest.raises(svc.Conflict):
            svc.merge_mr(s, a, wid, mr["id"])


def test_concurrent_writes_single_winner(F):
    (aid, bid, _), wid, _ = setup_hackathon(F)
    with transaction(F) as s:
        a = s.get(svc.User, aid)
        svc.create_branch(s, a, wid, "race", "main")
        head = svc.get_branch(s, wid, "race").head_commit_id
    results = []

    def go(i):
        try:
            with transaction(F) as s:
                a = s.get(svc.User, aid)
                svc.commit_to_branch(s, a, wid, "race", head, {"upsert_entries": {f"k{i}": E(str(i))}}, None, f"c{i}")
            results.append("ok")
        except svc.Conflict:
            results.append("conflict")
    ts = [threading.Thread(target=go, args=(i,)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count("ok") == 1 and results.count("conflict") == 5


def test_cross_workspace_commit_hidden(F):
    (aid, bid, cid), wid, _ = setup_hackathon(F)
    with transaction(F) as s:
        c = s.get(svc.User, cid)
        w2 = svc.create_workspace(s, c, "other", None)
        other_head = svc.get_branch(s, w2.id, "main").head_commit_id
        a = s.get(svc.User, aid)
        with pytest.raises(svc.NotFound):
            svc.get_context(s, a, wid, other_head)
