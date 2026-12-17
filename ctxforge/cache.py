"""Incremental SQLite index cache (OZ-007).

``load_or_build(root, files)`` returns the same ``RepoIndex`` that
``parser.build_index`` would, but only re-parses files whose content changed.

Fast path: stored (mtime, size) equal the scanned ones -> hit.  Otherwise the
sha1 of the scanned file is compared with the stored one (the scanner already
computed it) -> hit if equal (mtime is refreshed), miss otherwise.  Import
resolution is always re-run over the whole file set, because a change in one
file (new/deleted file) can alter the resolution of other files' imports.  The
raw (unresolved) imports are cached next to each FileIndex for that purpose.

Only ``<root>/.ctxforge/index.sqlite`` (or the explicit cache path) is ever
created, rebuilt or deleted by this module; user files are never touched.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Optional

from . import __version__
from . import parser as _parser
from .models import FileIndex, ImportEdge, Reference, RepoIndex, SourceFile, Symbol

SCHEMA_VERSION = "2"
CACHE_DIRNAME = ".ctxforge"
CACHE_FILENAME = "index.sqlite"

_SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE files(
    path TEXT PRIMARY KEY, sha1 TEXT NOT NULL, mtime REAL NOT NULL,
    size INTEGER NOT NULL, language TEXT, parsed_at REAL NOT NULL);
CREATE TABLE payload(path TEXT PRIMARY KEY, data TEXT NOT NULL);
"""


# ---------------------------------------------------------------- serialization

def sourcefile_to_dict(sf: SourceFile) -> dict[str, Any]:
    return {"path": sf.path, "abs_path": sf.abs_path, "language": sf.language,
            "size": sf.size, "mtime": sf.mtime, "sha1": sf.sha1}


def sourcefile_from_dict(d: dict[str, Any]) -> SourceFile:
    return SourceFile(path=d["path"], abs_path=d["abs_path"], language=d["language"],
                      size=d["size"], mtime=d["mtime"], sha1=d["sha1"])


def symbol_to_dict(s: Symbol) -> dict[str, Any]:
    return {"id": s.id, "name": s.name, "qualname": s.qualname, "kind": s.kind,
            "path": s.path, "start_line": s.start_line, "end_line": s.end_line,
            "signature": s.signature, "docstring": s.docstring, "parent": s.parent}


def symbol_from_dict(d: dict[str, Any]) -> Symbol:
    return Symbol(id=d["id"], name=d["name"], qualname=d["qualname"], kind=d["kind"],
                  path=d["path"], start_line=d["start_line"], end_line=d["end_line"],
                  signature=d["signature"], docstring=d.get("docstring"),
                  parent=d.get("parent"))


def reference_to_dict(r: Reference) -> dict[str, Any]:
    return {"src_path": r.src_path, "src_symbol": r.src_symbol, "name": r.name,
            "line": r.line, "kind": r.kind, "qualifier": r.qualifier, "qtype": r.qtype, "qonly": r.qonly}


def reference_from_dict(d: dict[str, Any]) -> Reference:
    return Reference(src_path=d["src_path"], src_symbol=d.get("src_symbol"),
                     name=d["name"], line=d["line"], kind=d.get("kind", "name"),
                     qualifier=d.get("qualifier"), qtype=d.get("qtype"),
                     qonly=bool(d.get("qonly", False)))


def importedge_to_dict(e: ImportEdge) -> dict[str, Any]:
    return {"src_path": e.src_path, "target": e.target, "resolved_path": e.resolved_path}


def importedge_from_dict(d: dict[str, Any]) -> ImportEdge:
    return ImportEdge(src_path=d["src_path"], target=d["target"],
                      resolved_path=d.get("resolved_path"))


def fileindex_to_dict(fi: FileIndex) -> dict[str, Any]:
    return {"file": sourcefile_to_dict(fi.file),
            "symbols": [symbol_to_dict(s) for s in fi.symbols],
            "references": [reference_to_dict(r) for r in fi.references],
            "imports": [importedge_to_dict(e) for e in fi.imports],
            "bases": fi.bases, "aliases": fi.aliases, "attr_types": fi.attr_types}


def fileindex_from_dict(d: dict[str, Any]) -> FileIndex:
    return FileIndex(file=sourcefile_from_dict(d["file"]),
                     symbols=[symbol_from_dict(x) for x in d["symbols"]],
                     references=[reference_from_dict(x) for x in d["references"]],
                     imports=[importedge_from_dict(x) for x in d["imports"]],
                     bases=d.get("bases") or {}, aliases=d.get("aliases") or {},
                     attr_types=d.get("attr_types") or {})


def _raw_to_list(raws) -> list[list]:
    return [[r.target, list(r.names), r.line] for r in raws]


def _raw_from_list(items) -> list:
    return [_parser.RawImport(target=t, names=tuple(n), line=ln) for t, n, ln in items]


# ---------------------------------------------------------------------- stats

@dataclass
class CacheStats:
    hits: int = 0
    misses: int = 0
    removed: int = 0
    elapsed_ms: float = 0.0
    rebuilt: bool = False   # cache file was (re)created from scratch this run


def effective_backend(backend: Optional[str] = None) -> str:
    """Normalised backend name used as cache key: "regex" or "treesitter"."""
    want = (backend or os.environ.get("CTXFORGE_BACKEND") or "auto").strip().lower()
    if want in ("regex", "re"):
        return "regex"
    try:
        return "treesitter" if _parser.treesitter_available() else "regex"
    except Exception:
        return "regex"


# ---------------------------------------------------------------------- cache

class IndexCache:
    """SQLite-backed store. ``IndexCache(path)``; default
    ``<root>/.ctxforge/index.sqlite`` via :meth:`for_root`."""

    def __init__(self, path: str):
        self.path = os.path.abspath(path)

    @classmethod
    def default_path(cls, root: str) -> str:
        return os.path.join(os.path.abspath(root), CACHE_DIRNAME, CACHE_FILENAME)

    @classmethod
    def for_root(cls, root: str) -> "IndexCache":
        return cls(cls.default_path(root))

    # -- connection management
    def _prepare_dir(self) -> None:
        d = os.path.dirname(self.path)
        os.makedirs(d, exist_ok=True)
        if os.path.basename(d) == CACHE_DIRNAME:
            gi = os.path.join(d, ".gitignore")
            if not os.path.exists(gi):
                try:
                    with open(gi, "w", encoding="utf-8") as fh:
                        fh.write("*\n")
                except OSError:
                    pass

    def _remove_db_files(self) -> None:
        for suffix in ("", "-wal", "-shm", "-journal"):
            try:
                os.remove(self.path + suffix)
            except FileNotFoundError:
                pass
            except OSError:
                pass

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30.0, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=30000")
        except sqlite3.DatabaseError:
            conn.close()
            raise
        return conn

    def _meta(self, conn: sqlite3.Connection) -> dict[str, str]:
        try:
            return dict(conn.execute("SELECT key, value FROM meta").fetchall())
        except sqlite3.OperationalError:
            return {}

    def _init_schema(self, conn: sqlite3.Connection, backend: str) -> None:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for t in ("meta", "files", "payload"):
                conn.execute(f"DROP TABLE IF EXISTS {t}")  # own cache tables only
            for stmt in _SCHEMA.strip().split(";"):
                if stmt.strip():
                    conn.execute(stmt)
            conn.executemany("INSERT INTO meta(key, value) VALUES(?, ?)", [
                ("schema_version", SCHEMA_VERSION),
                ("ctxforge_version", __version__),
                ("backend", backend)])
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    def open(self, backend: str) -> tuple[sqlite3.Connection, bool]:
        """Open a healthy, current-schema database. Returns (conn, rebuilt)."""
        self._prepare_dir()
        for attempt in (0, 1):
            rebuilt = not os.path.exists(self.path)
            try:
                conn = self._connect()
                try:
                    if not rebuilt:
                        ok = conn.execute("PRAGMA quick_check").fetchone()
                        if not ok or ok[0] != "ok":
                            raise sqlite3.DatabaseError("quick_check failed")
                    m = self._meta(conn)
                    want = {"schema_version": SCHEMA_VERSION,
                            "ctxforge_version": __version__, "backend": backend}
                    if m != want:
                        rebuilt = True
                        self._init_schema(conn, backend)
                    return conn, rebuilt
                except BaseException:
                    conn.close()
                    raise
            except sqlite3.DatabaseError:
                if attempt:
                    raise
                self._remove_db_files()
        raise RuntimeError("unreachable")

    # -- public ops
    def load_or_build(self, root: str, files: list[SourceFile],
                      backend: Optional[str] = None) -> tuple[RepoIndex, CacheStats]:
        t0 = time.perf_counter()
        stats = CacheStats()
        root = os.path.abspath(root) if root else root
        be = effective_backend(backend)
        conn, rebuilt = self.open(be)
        stats.rebuilt = rebuilt
        idx = RepoIndex(root=root)
        raws: dict[str, list] = {}
        try:
            rows = {r[0]: r for r in conn.execute(
                "SELECT path, sha1, mtime, size FROM files")}
            current = {f.path for f in files}
            to_write: list[tuple[SourceFile, FileIndex, list]] = []
            touch: list[SourceFile] = []
            for sf in files:
                row = rows.get(sf.path)
                fi = None
                if row is not None and row[3] == sf.size and row[1] == sf.sha1:
                    # sha1 is authoritative: scan() hashes every file anyway, and an
                    # edit that keeps size+mtime (coarse FS timestamps) must not hit.
                    got = conn.execute("SELECT data FROM payload WHERE path=?",
                                       (sf.path,)).fetchone()
                    if got is not None:
                        try:
                            d = json.loads(got[0])
                            fi = fileindex_from_dict(d["fi"])
                            fi.file = sf
                            raws[sf.path] = _raw_from_list(d["raw"])
                            if row[2] != sf.mtime:
                                touch.append(sf)
                        except (ValueError, KeyError, TypeError):
                            fi = None
                if fi is None:
                    fi, raw = _parser.parse_file_raw(sf, backend)
                    raws[sf.path] = raw
                    to_write.append((sf, fi, raw))
                    stats.misses += 1
                else:
                    stats.hits += 1
                idx.add(fi)
            gone = [p for p in rows if p not in current]
            stats.removed = len(gone)

            # Re-resolve imports over the whole file set (same logic as build_index).
            _parser.resolve_imports(root, idx.files, raws)
            _parser.resolve_references(idx)

            if to_write or touch or gone:
                now = time.time()
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for sf, fi, raw in to_write:
                        # store the unresolved-independent payload; resolution is redone on load
                        blob = json.dumps({"fi": fileindex_to_dict(fi),
                                           "raw": _raw_to_list(raw)},
                                          ensure_ascii=False, separators=(",", ":"))
                        conn.execute(
                            "INSERT OR REPLACE INTO files(path, sha1, mtime, size, language, parsed_at)"
                            " VALUES(?,?,?,?,?,?)",
                            (sf.path, sf.sha1, sf.mtime, sf.size, sf.language, now))
                        conn.execute("INSERT OR REPLACE INTO payload(path, data) VALUES(?,?)",
                                     (sf.path, blob))
                    for sf in touch:
                        conn.execute("UPDATE files SET mtime=? WHERE path=?", (sf.mtime, sf.path))
                    for p in gone:
                        conn.execute("DELETE FROM files WHERE path=?", (p,))
                        conn.execute("DELETE FROM payload WHERE path=?", (p,))
                    conn.execute("COMMIT")
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
        finally:
            conn.close()
        stats.elapsed_ms = (time.perf_counter() - t0) * 1000.0
        return idx, stats


def load_or_build(root: str, files: list[SourceFile], backend: Optional[str] = None,
                  cache_path: Optional[str] = None) -> tuple[RepoIndex, CacheStats]:
    """Incremental equivalent of ``parser.build_index(root, files, backend)``."""
    cache = IndexCache(cache_path) if cache_path else IndexCache.for_root(root)
    return cache.load_or_build(root, files, backend)
