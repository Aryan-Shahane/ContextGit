"""Pure diff, merge-base and deterministic three-way merge (no DB access)."""
from __future__ import annotations

import difflib
from collections.abc import Callable

MISSING = object()  # distinct sentinel; never JSON null


class AmbiguousMergeBase(Exception):
    """Multiple incomparable maximal common ancestors (unsupported)."""


def ancestors(commit_id: str, parents_of: Callable[[str], list[str]]) -> set[str]:
    seen, stack = set(), [commit_id]
    while stack:
        c = stack.pop()
        if c in seen:
            continue
        seen.add(c)
        stack.extend(parents_of(c))
    return seen


def merge_base(a: str, b: str, parents_of: Callable[[str], list[str]]) -> str | None:
    common = ancestors(a, parents_of) & ancestors(b, parents_of)
    if not common:
        return None
    # maximal = common ancestors that are not a proper ancestor of another common ancestor
    maximal = set(common)
    for c in common:
        for p in parents_of(c):
            maximal -= ancestors(p, parents_of)
    if len(maximal) != 1:
        raise AmbiguousMergeBase(f"multiple merge bases: {sorted(maximal)}")
    return next(iter(maximal))


def _items(snap: dict) -> dict:
    out = {}
    for k, v in snap["entries"].items():
        out[("entry", k)] = v
    for p, c in snap["files"].items():
        out[("file", p)] = c
    return out


def text_diff(before: str, after: str, name: str) -> str:
    return "".join(
        difflib.unified_diff(
            before.splitlines(keepends=True), after.splitlines(keepends=True),
            fromfile=f"a/{name}", tofile=f"b/{name}",
        )
    )


def diff_snapshots(a: dict, b: dict) -> dict:
    ia, ib = _items(a), _items(b)
    entries, files = [], []
    for key in sorted(set(ia) | set(ib)):
        kind, name = key
        va, vb = ia.get(key, MISSING), ib.get(key, MISSING)
        if va is not MISSING and vb is not MISSING and va == vb:
            continue
        change = "added" if va is MISSING else "deleted" if vb is MISSING else "modified"
        if kind == "entry":
            rec = {"key": name, "change": change,
                   "before": None if va is MISSING else va, "after": None if vb is MISSING else vb}
            if change == "modified":
                rec["provenance_only"] = (
                    {k: v for k, v in va.items() if k != "provenance"}
                    == {k: v for k, v in vb.items() if k != "provenance"}
                )
            entries.append(rec)
        else:
            files.append({"path": name, "change": change,
                          "diff": text_diff("" if va is MISSING else va, "" if vb is MISSING else vb, name)})
    return {"entries": entries, "files": files}


def three_way(base: dict, target: dict, source: dict) -> dict:
    """Return {merged, clean_changes, conflicts}.

    clean_changes: source changes that apply without conflict (T==B, S!=B).
    conflicts: items where T, S and B differ pairwise.
    merged: snapshot with clean changes applied and conflicts left at the target value.
    """
    ib, it, is_ = _items(base), _items(target), _items(source)
    clean, conflicts = [], []
    for key in sorted(set(ib) | set(it) | set(is_)):
        b, t, s = ib.get(key, MISSING), it.get(key, MISSING), is_.get(key, MISSING)
        if t == s or s == b:
            continue
        rec = {"type": key[0], "id": key[1], "base": _out(b), "target": _out(t), "source": _out(s)}
        if t == b:
            rec["change"] = "added" if b is MISSING else "deleted" if s is MISSING else "modified"
            clean.append(rec)
        else:
            if key[0] == "file" and b is not MISSING and t is not MISSING and s is not MISSING:
                rec["source_diff"] = text_diff(t, s, key[1])
            conflicts.append(rec)
    return {"clean_changes": clean, "conflicts": conflicts}


def _out(v):
    return None if v is MISSING else v


def build_merged(target: dict, clean: list[dict], conflicts: list[dict],
                 selected: set[tuple[str, str]], resolutions: dict[tuple[str, str], dict]) -> dict:
    """Apply selected clean changes and resolved conflicts on top of target."""
    entries, files = dict(target["entries"]), dict(target["files"])
    for rec in clean:
        k = (rec["type"], rec["id"])
        if k not in selected:
            continue
        _set(entries, files, k, rec["source"])
    for rec in conflicts:
        k = (rec["type"], rec["id"])
        r = resolutions.get(k)
        if r is None:
            raise KeyError(k)
        if r["choice"] == "take_source":
            _set(entries, files, k, rec["source"])
        elif r["choice"] == "custom":
            _set(entries, files, k, r["value"])
        # keep_target: nothing to do
    return {"schema_version": target["schema_version"], "entries": entries, "files": files}


def _set(entries: dict, files: dict, k: tuple[str, str], value) -> None:
    store = entries if k[0] == "entry" else files
    if value is None:
        store.pop(k[1], None)
    else:
        store[k[1]] = value


SIM_THRESHOLD = 0.6


def advisory_duplicates(snapshot: dict, changed_keys: list[str]) -> list[dict]:
    """Heuristic (token Jaccard on title+value). Advisory only, never authoritative."""
    def toks(e):
        return set(w for w in (e["title"] + " " + e["value"]).lower().split() if len(w) > 2)
    out = []
    for k in changed_keys:
        e = snapshot["entries"].get(k)
        if not e:
            continue
        for k2, e2 in snapshot["entries"].items():
            if k2 == k or k2 in changed_keys and k2 < k:
                continue
            a, b = toks(e), toks(e2)
            if a and b and len(a & b) / len(a | b) >= SIM_THRESHOLD:
                out.append({"keys": [k, k2], "heuristic": "token-jaccard",
                            "note": "possible overlap; advisory only"})
    return out
