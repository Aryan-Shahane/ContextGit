import pytest

from contextgit import merge as m
from contextgit import versioning as v


def E(value, kind="decision", status="accepted"):
    return {"kind": kind, "title": "t", "value": value, "status": status, "provenance": {}}


def snap(entries=None, files=None):
    return v.normalize_snapshot({"entries": entries or {}, "files": files or {}})


def test_canonical_hash_stable_and_order_independent():
    a = snap({"a.x": E("1"), "b.y": E("2")}, {"r.md": "x\r\ny"})
    b = snap({"b.y": E("2"), "a.x": E("1")}, {"r.md": "x\ny"})
    assert v.snapshot_hash(a) == v.snapshot_hash(b)
    assert v.snapshot_hash(a) != v.snapshot_hash(snap({"a.x": E("1")}))


@pytest.mark.parametrize("p", ["../x.md", "/abs.md", "a\\b.md", "a/../b.md", "x.exe", "a\x00.md", "a//b.md", ""])
def test_unsafe_paths_rejected(p):
    with pytest.raises(v.ValidationError):
        v.validate_path(p)


def test_size_limits():
    with pytest.raises(v.TooLarge):
        snap(files={"big.md": "x" * (v.MAX_FILE_BYTES + 1)})
    with pytest.raises(v.ValidationError):
        snap({"bad key": E("1")})
    with pytest.raises(v.ValidationError):
        snap({"k": {"kind": "nope", "title": "t", "value": "v"}})


def test_patch_apply_and_delete():
    b = snap({"a": E("1")}, {"f.md": "x"})
    n = v.apply_patch(b, {"upsert_entries": {"c": E("3")}, "delete_entries": ["a"], "delete_files": ["f.md"]})
    assert set(n["entries"]) == {"c"} and n["files"] == {}
    with pytest.raises(v.ValidationError):
        v.apply_patch(b, {"delete_entries": ["zzz"]})


def test_three_way_cases():
    B = snap({"same": E("1"), "t": E("1"), "s": E("1"), "dm": E("1"), "both": E("1")}, {"f.md": "a"})
    T = snap({"same": E("1"), "t": E("2"), "s": E("1"), "dm": E("2"), "both": E("T"), "addt": E("x"), "addboth": E("T")},
             {"f.md": "a"})
    S = snap({"same": E("1"), "t": E("1"), "s": E("2"), "both": E("S"), "adds": E("y"), "addboth": E("S")},
             {"f.md": "b"})
    r = m.three_way(B, T, S)
    clean = {(c["type"], c["id"]): c["change"] for c in r["clean_changes"]}
    assert clean[("entry", "s")] == "modified"
    assert clean[("entry", "adds")] == "added"
    assert clean[("file", "f.md")] == "modified"
    assert ("entry", "t") not in clean  # S == B keeps target
    conf = {c["id"] for c in r["conflicts"]}
    assert conf == {"dm", "both", "addboth"}  # delete/modify, modify/modify, add/add differing


def test_deletion_propagates_and_identical_changes_ignored():
    B = snap({"a": E("1"), "b": E("1")})
    T = snap({"a": E("1"), "b": E("2")})
    S = snap({"b": E("2")})  # deletes a, identical change to b
    r = m.three_way(B, T, S)
    assert [(c["id"], c["change"]) for c in r["clean_changes"]] == [("a", "deleted")]
    assert r["conflicts"] == []


def test_build_merged_partial_and_custom():
    B = snap({"a": E("1")})
    T = snap({"a": E("T")})
    S = snap({"a": E("S"), "n1": E("x"), "n2": E("y")})
    r = m.three_way(B, T, S)
    merged = m.build_merged(T, r["clean_changes"], r["conflicts"], {("entry", "n1")},
                            {("entry", "a"): {"choice": "custom", "value": E("C")}})
    assert merged["entries"]["a"]["value"] == "C"
    assert "n1" in merged["entries"] and "n2" not in merged["entries"]


def test_merge_base_graph():
    g = {"C0": [], "A": ["C0"], "B": ["C0"], "M": ["A", "B"], "B2": ["B"]}
    p = lambda c: g[c]
    assert m.merge_base("A", "B", p) == "C0"
    assert m.merge_base("M", "B2", p) == "B"
    assert m.merge_base("A", "M", p) == "A"


def test_ambiguous_merge_base():
    # criss-cross: X,Y each merge A and B
    g = {"R": [], "A": ["R"], "B": ["R"], "X": ["A", "B"], "Y": ["A", "B"]}
    with pytest.raises(m.AmbiguousMergeBase):
        m.merge_base("X", "Y", lambda c: g[c])


def test_diff_provenance_only():
    a = snap({"k": E("1")})
    e2 = E("1"); e2["provenance"] = {"source": "exp"}
    d = m.diff_snapshots(a, snap({"k": e2}))
    assert d["entries"][0]["provenance_only"] is True


def test_advisory_duplicates_labelled():
    s = snap({"db.main": {**E("use postgres for primary storage"), "title": "primary database"},
              "storage.primary": {**E("use postgres for primary storage"), "title": "primary database"}})
    out = m.advisory_duplicates(s, ["db.main"])
    assert out and out[0]["heuristic"] == "token-jaccard"
