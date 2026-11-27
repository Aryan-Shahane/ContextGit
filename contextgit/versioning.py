"""Snapshot schema, validation, canonicalization, hashing and patches."""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from typing import Any

SCHEMA_VERSION = 1
KINDS = {"fact", "requirement", "decision", "preference", "experiment", "open_question"}
STATUSES = {"proposed", "accepted", "rejected"}

MAX_FILE_BYTES = 128 * 1024
MAX_SNAPSHOT_BYTES = 1024 * 1024
MAX_ENTRIES = 2000
MAX_FILES = 200
MAX_KEY_LEN = 128
MAX_PATH_LEN = 200

KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
ALLOWED_EXT = {".md", ".txt", ".json"}


class ValidationError(ValueError):
    """Invalid snapshot, patch or path (maps to HTTP 400)."""


class TooLarge(ValidationError):
    """Payload over configured bounds (maps to HTTP 413)."""


def normalize_text(s: str) -> str:
    return s.replace("\r\n", "\n").replace("\r", "\n")


def validate_path(p: str) -> str:
    if not isinstance(p, str) or not p:
        raise ValidationError("file path must be a non-empty string")
    if len(p) > MAX_PATH_LEN:
        raise ValidationError("file path too long")
    if "\\" in p or _CTRL.search(p) or p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        raise ValidationError(f"unsafe file path: {p!r}")
    if unicodedata.normalize("NFC", p) != p:
        raise ValidationError(f"file path must be NFC-normalized: {p!r}")
    parts = p.split("/")
    for part in parts:
        if part in ("", ".", "..") or part.startswith(" ") or part.endswith((" ", ".")):
            raise ValidationError(f"unsafe file path: {p!r}")
    ext = "." + parts[-1].rsplit(".", 1)[-1].lower() if "." in parts[-1] else ""
    if ext not in ALLOWED_EXT:
        raise ValidationError(f"only {sorted(ALLOWED_EXT)} files are allowed: {p!r}")
    return p


def validate_key(k: str) -> str:
    if not isinstance(k, str) or not KEY_RE.match(k):
        raise ValidationError(f"invalid entry key {k!r} (use letters, digits, '.', '_', '-'; max {MAX_KEY_LEN})")
    return k


def _str(v: Any, field: str, maxlen: int = 20000) -> str:
    if not isinstance(v, str):
        raise ValidationError(f"{field} must be a string")
    v = normalize_text(v)
    if len(v.encode()) > maxlen:
        raise TooLarge(f"{field} too large")
    return v


def normalize_entry(key: str, e: Any) -> dict:
    validate_key(key)
    if not isinstance(e, dict):
        raise ValidationError(f"entry {key} must be an object")
    extra = set(e) - {"kind", "title", "value", "status", "provenance"}
    if extra:
        raise ValidationError(f"entry {key} has unknown fields {sorted(extra)}")
    kind = e.get("kind")
    status = e.get("status", "proposed")
    if kind not in KINDS:
        raise ValidationError(f"entry {key}: kind must be one of {sorted(KINDS)}")
    if status not in STATUSES:
        raise ValidationError(f"entry {key}: status must be one of {sorted(STATUSES)}")
    prov = e.get("provenance") or {}
    if not isinstance(prov, dict) or set(prov) - {"source", "reference"}:
        raise ValidationError(f"entry {key}: provenance allows only source/reference")
    out_prov = {k: _str(v, f"{key}.provenance.{k}", 2000) for k, v in prov.items()}
    return {
        "kind": kind,
        "title": _str(e.get("title", key), f"{key}.title", 500),
        "value": _str(e.get("value", ""), f"{key}.value"),
        "status": status,
        "provenance": out_prov,
    }


def normalize_snapshot(snap: Any) -> dict:
    if not isinstance(snap, dict):
        raise ValidationError("snapshot must be an object")
    if set(snap) - {"schema_version", "entries", "files"}:
        raise ValidationError("snapshot has unknown top-level fields")
    if snap.get("schema_version", SCHEMA_VERSION) != SCHEMA_VERSION:
        raise ValidationError("unsupported schema_version")
    entries = snap.get("entries") or {}
    files = snap.get("files") or {}
    if not isinstance(entries, dict) or not isinstance(files, dict):
        raise ValidationError("entries and files must be objects")
    if len(entries) > MAX_ENTRIES or len(files) > MAX_FILES:
        raise TooLarge("too many entries or files")
    ne = {k: normalize_entry(k, v) for k, v in entries.items()}
    nf = {}
    for p, c in files.items():
        validate_path(p)
        c = normalize_text(c) if isinstance(c, str) else None
        if c is None:
            raise ValidationError(f"file {p} content must be a string")
        if len(c.encode()) > MAX_FILE_BYTES:
            raise TooLarge(f"file {p} exceeds {MAX_FILE_BYTES} bytes")
        nf[p] = c
    out = {"schema_version": SCHEMA_VERSION, "entries": ne, "files": nf}
    if len(canonical_json(out).encode()) > MAX_SNAPSHOT_BYTES:
        raise TooLarge(f"snapshot exceeds {MAX_SNAPSHOT_BYTES} bytes")
    return out


def canonical_json(snap: dict) -> str:
    return json.dumps(snap, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def snapshot_hash(snap: dict) -> str:
    return hashlib.sha256(canonical_json(snap).encode("utf-8")).hexdigest()


def empty_snapshot() -> dict:
    return {"schema_version": SCHEMA_VERSION, "entries": {}, "files": {}}


def apply_patch(base: dict, patch: dict) -> dict:
    """patch: {upsert_entries, delete_entries, upsert_files, delete_files}."""
    if not isinstance(patch, dict):
        raise ValidationError("patch must be an object")
    allowed = {"upsert_entries", "delete_entries", "upsert_files", "delete_files"}
    if set(patch) - allowed:
        raise ValidationError(f"patch has unknown fields {sorted(set(patch) - allowed)}")
    entries = dict(base["entries"])
    files = dict(base["files"])
    for k in patch.get("delete_entries") or []:
        if k not in entries:
            raise ValidationError(f"cannot delete missing entry {k}")
        del entries[k]
    for p in patch.get("delete_files") or []:
        if p not in files:
            raise ValidationError(f"cannot delete missing file {p}")
        del files[p]
    for k, e in (patch.get("upsert_entries") or {}).items():
        entries[k] = e
    for p, c in (patch.get("upsert_files") or {}).items():
        files[p] = c
    return normalize_snapshot({"schema_version": SCHEMA_VERSION, "entries": entries, "files": files})
