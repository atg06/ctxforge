"""Shareable index bundles (OZ-018): export/import the index cache for teams/CI.

A ``.ctxbundle`` is a gzip-compressed JSON document::

    {"manifest": {format_version, ctxforge_version, backend, created_at,
                  file_count, files: {path: sha1}, content_sha256},
     "index": {path: {"fi": ..., "raw": ..., "language": ...}}}

``content_sha256`` is the SHA-256 of the canonical JSON of ``index``.  Paths are
repo-relative POSIX; no absolute paths or environment details are stored.
Importing never executes code (plain JSON only) and only inserts entries whose
local file sha1 matches into ``<root>/.ctxforge/index.sqlite``.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import posixpath
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from . import __version__
from . import cache as _cache
from .scanner import scan

BUNDLE_FORMAT_VERSION = 1
MAX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
MAX_JSON_DEPTH = 64
_SHA1_RE = re.compile(r"^[0-9a-f]{40}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class BundleError(ValueError):
    """Raised for invalid, corrupt, unsafe or incompatible bundles."""


@dataclass
class BundleInfo:
    path: str
    format_version: int
    ctxforge_version: str
    backend: str
    created_at: str
    file_count: int
    content_sha256: str
    size_bytes: int = 0
    files: dict = field(default_factory=dict)


@dataclass
class ImportStats:
    total: int = 0
    imported: int = 0
    skipped_changed: int = 0
    skipped_missing: int = 0
    verified: bool = False
    skipped_paths: list = field(default_factory=list)


# ------------------------------------------------------------------ helpers

def _canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":")).encode("utf-8")


def _content_sha256(index: dict) -> str:
    return hashlib.sha256(_canonical(index)).hexdigest()


def _safe_path(p: Any) -> str:
    """Validate a bundle path; return it normalised or raise BundleError."""
    if not isinstance(p, str) or not p or "\x00" in p:
        raise BundleError(f"Unsafe path in bundle: {p!r}")
    if "\\" in p or p.startswith("/") or re.match(r"^[A-Za-z]:", p):
        raise BundleError(f"Unsafe path in bundle: {p!r}")
    if any(part in ("..", "") for part in p.split("/")):
        raise BundleError(f"Unsafe path in bundle: {p!r}")
    norm = posixpath.normpath(p)
    if norm != p or norm.startswith("../") or norm == "..":
        raise BundleError(f"Unsafe path in bundle: {p!r}")
    return norm


def _check_depth(text: str, limit: int = MAX_JSON_DEPTH) -> None:
    depth = 0
    in_str = False
    esc = False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
            if depth > limit:
                raise BundleError("Bundle JSON is nested too deeply")
        elif ch in "]}":
            depth -= 1


def _read_bundle(path: str) -> tuple[dict, dict, int]:
    """Return (manifest, index, compressed_size) after structural checks."""
    try:
        import os
        csize = os.path.getsize(path)
        with gzip.open(path, "rb") as fh:
            raw = fh.read(MAX_UNCOMPRESSED_BYTES + 1)
    except FileNotFoundError:
        raise BundleError(f"Bundle not found: {path}")
    except (OSError, EOFError, gzip.BadGzipFile) as e:
        raise BundleError(f"Not a valid bundle (gzip error): {e}")
    if len(raw) > MAX_UNCOMPRESSED_BYTES:
        raise BundleError("Bundle exceeds the maximum uncompressed size")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise BundleError("Not a valid bundle (bad encoding)")
    _check_depth(text)
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError):
        raise BundleError("Not a valid bundle (bad JSON)")
    if not isinstance(doc, dict) or not isinstance(doc.get("manifest"), dict) \
            or not isinstance(doc.get("index"), dict):
        raise BundleError("Not a valid bundle (missing manifest or index)")
    m = doc["manifest"]
    need = ("format_version", "ctxforge_version", "backend", "created_at",
            "file_count", "files", "content_sha256")
    for k in need:
        if k not in m:
            raise BundleError(f"Invalid manifest: missing '{k}'")
    if not isinstance(m["files"], dict) or not isinstance(m["content_sha256"], str) \
            or not isinstance(m["file_count"], int) or isinstance(m["file_count"], bool):
        raise BundleError("Invalid manifest: bad field types")
    return m, doc["index"], csize


# ------------------------------------------------------------------- export

def export_bundle(root: str, out_path: str, backend: Optional[str] = None) -> BundleInfo:
    """Write the (up-to-date) index of ``root`` to ``out_path`` (.ctxbundle)."""
    import os
    root = os.path.abspath(root)
    files = scan(root)
    be = _cache.effective_backend(backend)
    cache = _cache.IndexCache.for_root(root)
    cache.load_or_build(root, files, backend)
    conn, _ = cache.open(be)
    try:
        rows = {p: d for p, d in conn.execute("SELECT path, data FROM payload")}
    finally:
        conn.close()
    index: dict[str, Any] = {}
    shas: dict[str, str] = {}
    for sf in files:
        data = rows.get(sf.path)
        if data is None:
            continue
        p = _safe_path(sf.path)
        entry = json.loads(data)
        entry["fi"]["file"]["abs_path"] = ""          # never leak local paths
        entry["fi"]["file"]["mtime"] = 0.0
        entry["language"] = sf.language
        index[p] = entry
        shas[p] = sf.sha1
    manifest = {
        "format_version": BUNDLE_FORMAT_VERSION,
        "ctxforge_version": __version__,
        "backend": be,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "file_count": len(index),
        "files": shas,
        "content_sha256": _content_sha256(index),
    }
    blob = json.dumps({"manifest": manifest, "index": index}, sort_keys=True,
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    out_path = os.path.abspath(out_path)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    tmp = f"{out_path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp, "wb") as raw_fh:
            with gzip.GzipFile(fileobj=raw_fh, mode="wb", mtime=0) as gz:
                gz.write(blob)
        os.replace(tmp, out_path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return _info(out_path, manifest, os.path.getsize(out_path))


def _info(path: str, m: dict, size: int) -> BundleInfo:
    return BundleInfo(path=path, format_version=m["format_version"],
                      ctxforge_version=m["ctxforge_version"], backend=m["backend"],
                      created_at=m["created_at"], file_count=m["file_count"],
                      content_sha256=m["content_sha256"], size_bytes=size,
                      files=dict(m["files"]))


def bundle_info(path: str) -> BundleInfo:
    """Read manifest only-semantics (full structural check, no import)."""
    m, _index, csize = _read_bundle(path)
    return _info(path, m, csize)


# ------------------------------------------------------------------- import

def import_bundle(root: str, bundle_path: str, verify: bool = True) -> ImportStats:
    """Load matching entries of a bundle into the local SQLite cache of ``root``."""
    import os
    m, index, _ = _read_bundle(bundle_path)
    if m["format_version"] != BUNDLE_FORMAT_VERSION:
        raise BundleError(f"Unsupported bundle format version: {m['format_version']!r} "
                          f"(expected {BUNDLE_FORMAT_VERSION})")
    if m["ctxforge_version"] != __version__:
        raise BundleError(f"Bundle was made by ctxforge {m['ctxforge_version']}, "
                          f"this is {__version__}; re-export it")
    be = _cache.effective_backend(None)
    if m["backend"] != be:
        raise BundleError(f"Bundle backend '{m['backend']}' differs from local "
                          f"backend '{be}'")
    # path safety (always, regardless of verify)
    for p in list(m["files"]) + list(index):
        _safe_path(p)
    if set(m["files"]) != set(index) or m["file_count"] != len(index):
        raise BundleError("Manifest does not match bundle contents")
    for p, s in m["files"].items():
        if not isinstance(s, str) or not _SHA1_RE.match(s):
            raise BundleError(f"Invalid sha1 for {p!r}")
    if verify:
        if _content_sha256(index) != m["content_sha256"]:
            raise BundleError("Integrity check failed: content_sha256 mismatch")

    root = os.path.abspath(root)
    local = {sf.path: sf for sf in scan(root)}
    stats = ImportStats(total=len(index), verified=bool(verify))
    rows = []
    now = time.time()
    for p in sorted(index):
        sf = local.get(p)
        if sf is None:
            stats.skipped_missing += 1
            stats.skipped_paths.append(p)
            continue
        if sf.sha1 != m["files"][p]:
            stats.skipped_changed += 1
            stats.skipped_paths.append(p)
            continue
        entry = index[p]
        try:
            fid = entry["fi"]
            fid["file"].update({"path": p, "abs_path": sf.abs_path, "size": sf.size,
                                "mtime": sf.mtime, "sha1": sf.sha1,
                                "language": sf.language})
            fx = _cache.fileindex_from_dict(fid)      # shape validation
            _cache._raw_from_list(entry["raw"])
            # entries may only describe their own file: a poisoned bundle must not
            # smuggle foreign / traversal paths into rendered output
            for sy in fx.symbols:
                if sy.path != p:
                    raise BundleError(f"Malformed index entry for {p!r} (symbol path {sy.path!r})")
            for im in fx.imports:
                rp = getattr(im, "resolved_path", None)
                if rp:
                    _safe_path(rp)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise BundleError(f"Malformed index entry for {p!r}")
        blob = json.dumps({"fi": fid, "raw": entry["raw"]}, ensure_ascii=False,
                          separators=(",", ":"))
        rows.append((sf, blob))
    if rows:
        conn, _ = _cache.IndexCache.for_root(root).open(be)
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for sf, blob in rows:
                    conn.execute(
                        "INSERT OR REPLACE INTO files(path, sha1, mtime, size, language, parsed_at)"
                        " VALUES(?,?,?,?,?,?)",
                        (sf.path, sf.sha1, sf.mtime, sf.size, sf.language, now))
                    conn.execute("INSERT OR REPLACE INTO payload(path, data) VALUES(?,?)",
                                 (sf.path, blob))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
    stats.imported = len(rows)
    return stats
