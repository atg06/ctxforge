"""Context traces (OZ-015): "what did the agent see?".

Every pack can be recorded as one JSON line in
``<root>/.ctxforge/traces/YYYY-MM-DD.jsonl`` (UTC date, append-only).
Only keys and metadata are stored -- never source code text.

Tracing is opt-in: set ``CTXFORGE_TRACE=1`` (``0``/unset disables it).
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional, Union

try:  # POSIX
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows
    _fcntl = None
try:  # Windows
    import msvcrt as _msvcrt
except ImportError:
    _msvcrt = None

SOURCES = ("cli", "mcp", "api", "vscode")
ENV_VAR = "CTXFORGE_TRACE"
_TRUTHY = {"1", "true", "yes", "on"}
_REASON_MAX = 160
_DROPPED_TOP = 20
_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.jsonl$")
_THREAD_LOCK = threading.Lock()


def tracing_enabled() -> bool:
    """True when ``CTXFORGE_TRACE`` is set to a truthy value (default: off)."""
    return os.environ.get(ENV_VAR, "").strip().lower() in _TRUTHY


def _version() -> str:
    try:
        from . import __version__
        return __version__
    except Exception:  # pragma: no cover
        return "unknown"


def _now() -> datetime:
    return datetime.now(timezone.utc)


_LAST_TS: list = [None]


def _next_ts() -> datetime:
    """Strictly increasing (per process) UTC timestamp, microsecond resolution."""
    with _THREAD_LOCK:
        now = _now()
        last = _LAST_TS[0]
        if last is not None and now <= last:
            now = last + timedelta(microseconds=1)
        _LAST_TS[0] = now
        return now


class _FileLock:
    """Cross-process advisory lock on a sidecar file (POSIX + Windows)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.fh = None

    def __enter__(self):
        _THREAD_LOCK.acquire()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.fh = open(self.path, "a+b")
            if _fcntl is not None:
                _fcntl.flock(self.fh.fileno(), _fcntl.LOCK_EX)
            elif _msvcrt is not None:  # pragma: no cover
                self.fh.seek(0)
                while True:
                    try:
                        _msvcrt.locking(self.fh.fileno(), _msvcrt.LK_LOCK, 1)
                        break
                    except OSError:
                        continue
        except BaseException:
            self._release()
            raise
        return self

    def _release(self) -> None:
        try:
            if self.fh is not None:
                try:
                    if _fcntl is not None:
                        _fcntl.flock(self.fh.fileno(), _fcntl.LOCK_UN)
                    elif _msvcrt is not None:  # pragma: no cover
                        self.fh.seek(0)
                        _msvcrt.locking(self.fh.fileno(), _msvcrt.LK_UNLCK, 1)
                finally:
                    self.fh.close()
                    self.fh = None
        finally:
            _THREAD_LOCK.release()

    def __exit__(self, *exc) -> None:
        self._release()


def _posix(p: str) -> str:
    return str(p).replace("\\", "/")


def summarize_diff(diff: Any) -> dict[str, list[list[int]]]:
    """Reduce a diff (unified text or ``{path: [(start, end)]}``) to
    ``{path: [[start, end], ...]}``. Diff content is never kept."""
    if not diff:
        return {}
    if isinstance(diff, str):
        from .rank import parse_unified_diff
        diff = parse_unified_diff(diff)
    out: dict[str, list[list[int]]] = {}
    for path, rngs in dict(diff).items():
        clean = []
        for r in rngs or []:
            try:
                a, b = int(r[0]), int(r[1])
            except (TypeError, ValueError, IndexError):
                continue
            clean.append([a, b])
        if clean:
            out[_posix(path)] = clean
    return dict(sorted(out.items()))


def _res_name(r: Any) -> str:
    return r.name.lower() if hasattr(r, "name") else str(r).lower()


def _reasons(rs: Any) -> list[str]:
    return [str(x)[:_REASON_MAX] for x in list(rs or [])[:3]]


def _since_dt(since: Union[None, str, datetime]) -> Optional[datetime]:
    if since is None:
        return None
    if isinstance(since, datetime):
        return since if since.tzinfo else since.replace(tzinfo=timezone.utc)
    s = str(since).strip()
    m = re.fullmatch(r"(\d+)\s*([dhm])", s)
    if m:
        n, u = int(m.group(1)), m.group(2)
        return _now() - timedelta(**{{"d": "days", "h": "hours", "m": "minutes"}[u]: n})
    dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


class TraceStore:
    """Append-only JSONL trace store under ``<root>/.ctxforge/traces``."""

    def __init__(self, root: str = ".", enabled: Optional[bool] = None) -> None:
        self.root = os.path.abspath(root)
        self.dir = Path(self.root) / ".ctxforge" / "traces"
        self._enabled = enabled

    @property
    def enabled(self) -> bool:
        return tracing_enabled() if self._enabled is None else bool(self._enabled)

    # ------------------------------------------------------------ writing
    def build_record(self, pack_output: Any, *, source: str = "api", query: Optional[str] = None,
                     files: Optional[list] = None, diff_summary: Any = None, budget: Optional[int] = None,
                     format: Optional[str] = None, duration_ms: Optional[float] = None,
                     extra: Optional[dict] = None, trace_id: Optional[str] = None,
                     ts: Optional[datetime] = None) -> dict:
        ts = ts or _now()
        res = pack_output.result
        chosen = {c.key for c, _ in res.items}
        items = [{
            "key": c.key, "resolution": _res_name(r), "tokens": int(c.costs.get(r, 0)),
            "score": round(float(c.score), 6), "reasons": _reasons(c.reasons),
        } for c, r in res.items]
        pool: dict[str, Any] = {}
        for c in list(getattr(res, "dropped", []) or []) + list(getattr(pack_output, "candidates", []) or []):
            if c.key not in chosen:
                pool.setdefault(c.key, c)
        dropped = sorted(pool.values(), key=lambda c: (-c.score, c.key))
        stats = {k: v for k, v in dict(getattr(res, "stats", {}) or {}).items()
                 if isinstance(v, (int, float, str, bool)) or v is None}
        stats["n_candidates"] = len(chosen | set(pool))
        stats["n_dropped"] = len(pool)
        return {
            "id": trace_id or self._new_id(ts),
            "ts": ts.isoformat(timespec="microseconds"),
            "ctxforge_version": _version(),
            "source": source,
            "query": query,
            "files": [_posix(f) for f in (files or [])],
            "diff": summarize_diff(diff_summary),
            "budget": int(budget if budget is not None else res.budget),
            "used_tokens": int(res.used_tokens),
            "format": format or getattr(pack_output, "format", None),
            "duration_ms": None if duration_ms is None else round(float(duration_ms), 3),
            "items": items,
            "dropped_top": [{"key": c.key, "score": round(float(c.score), 6)}
                            for c in dropped[:_DROPPED_TOP]],
            "stats": stats,
            "extra": extra or {},
        }

    @staticmethod
    def _new_id(ts: datetime) -> str:
        return ts.strftime("%Y%m%dT%H%M%S") + f"{ts.microsecond:06d}-" + secrets.token_hex(2)

    def record(self, pack_output: Any, *, source: str = "api", query: Optional[str] = None,
               files: Optional[list] = None, diff_summary: Any = None, budget: Optional[int] = None,
               format: Optional[str] = None, duration_ms: Optional[float] = None,
               extra: Optional[dict] = None) -> Optional[str]:
        """Append one trace; returns its id, or None when tracing is disabled."""
        if not self.enabled:
            return None
        if source not in SOURCES:
            raise ValueError(f"source must be one of {SOURCES}, got {source!r}")
        ts = _next_ts()
        rec = self.build_record(pack_output, source=source, query=query, files=files,
                                diff_summary=diff_summary, budget=budget, format=format,
                                duration_ms=duration_ms, extra=extra, ts=ts)
        line = (json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / f"{ts.strftime('%Y-%m-%d')}.jsonl"
        with _FileLock(self.dir / ".lock"):
            with open(path, "ab") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
        return rec["id"]

    # ------------------------------------------------------------ reading
    def _files(self) -> list[Path]:
        if not self.dir.is_dir():
            return []
        return sorted(p for p in self.dir.iterdir() if _FILE_RE.match(p.name))

    def _iter_all(self):
        for p in self._files():
            try:
                with open(p, "r", encoding="utf-8") as fh:
                    for ln in fh:
                        ln = ln.strip()
                        if not ln:
                            continue
                        try:
                            rec = json.loads(ln)
                        except ValueError:
                            continue  # torn/corrupt line: skip
                        if isinstance(rec, dict) and "id" in rec:
                            yield rec
            except OSError:
                continue

    def list_traces(self, limit: int = 20, since: Union[None, str, datetime] = None,
                    source: Optional[str] = None) -> list[dict]:
        """Newest first. ``since``: datetime, ISO string, or ``"7d"``/``"12h"``/``"30m"``."""
        cut = _since_dt(since)
        out = []
        for rec in self._iter_all():
            if source and rec.get("source") != source:
                continue
            if cut is not None:
                try:
                    if datetime.fromisoformat(rec["ts"]) < cut:
                        continue
                except (KeyError, ValueError):
                    continue
            out.append(rec)
        out.sort(key=lambda r: r["id"], reverse=True)
        return out[:limit] if limit else out

    def get_trace(self, trace_id: str) -> Optional[dict]:
        """Exact id, or a unique id prefix. Returns None when not found/ambiguous."""
        hits = [r for r in self._iter_all() if r["id"] == trace_id]
        if hits:
            return hits[-1]
        hits = [r for r in self._iter_all() if r["id"].startswith(trace_id)] if trace_id else []
        return hits[0] if len(hits) == 1 else None

    def _resolve(self, t: Union[str, dict]) -> dict:
        if isinstance(t, dict):
            return t
        rec = self.get_trace(t)
        if rec is None:
            raise KeyError(f"trace not found: {t}")
        return rec

    def diff_traces(self, a: Union[str, dict], b: Union[str, dict]) -> dict:
        return diff_traces(self._resolve(a), self._resolve(b))

    def why_missing(self, trace: Union[str, dict], key: str) -> dict:
        return why_missing(self._resolve(trace), key)

    # ---------------------------------------------------------- retention
    def prune(self, max_days: int = 30, max_mb: float = 50) -> list[str]:
        """Delete day files older than ``max_days`` and the oldest files until the
        store fits in ``max_mb``. Returns removed file names."""
        removed: list[str] = []
        cutoff = (_now() - timedelta(days=max_days)).strftime("%Y-%m-%d")
        with _FileLock(self.dir / ".lock") if self.dir.is_dir() else _NullCtx():
            files = self._files()
            for p in list(files):
                if p.stem < cutoff:
                    p.unlink(missing_ok=True)
                    removed.append(p.name)
                    files.remove(p)
            limit = int(max_mb * 1024 * 1024)
            total = sum(p.stat().st_size for p in files)
            while files and total > limit:
                p = files.pop(0)
                total -= p.stat().st_size
                p.unlink(missing_ok=True)
                removed.append(p.name)
        return removed


class _NullCtx:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return None


# ------------------------------------------------------------- analysis
def diff_traces(a: dict, b: dict) -> dict:
    """Compare two trace records (``a`` = before, ``b`` = after)."""
    ia = {i["key"]: i for i in a.get("items", [])}
    ib = {i["key"]: i for i in b.get("items", [])}
    added = [ib[k] for k in ib if k not in ia]
    removed = [ia[k] for k in ia if k not in ib]
    changed = [{"key": k, "from": ia[k]["resolution"], "to": ib[k]["resolution"],
                "tokens_from": ia[k]["tokens"], "tokens_to": ib[k]["tokens"]}
               for k in ia if k in ib and ia[k]["resolution"] != ib[k]["resolution"]]
    ua, ub = int(a.get("used_tokens", 0)), int(b.get("used_tokens", 0))
    return {
        "a": a.get("id"), "b": b.get("id"),
        "added": added, "removed": removed, "changed": changed,
        "unchanged": sum(1 for k in ia if k in ib and ia[k]["resolution"] == ib[k]["resolution"]),
        "tokens_a": ua, "tokens_b": ub, "token_delta": ub - ua,
        "query_changed": a.get("query") != b.get("query"),
    }


def why_missing(trace: dict, key: str) -> dict:
    """Explain why ``key`` was not (or was) in the packed context."""
    for i in trace.get("items", []):
        if i["key"] == key:
            return {"key": key, "status": "selected", "resolution": i["resolution"],
                    "tokens": i["tokens"], "score": i["score"],
                    "message": f"{key} was selected at {i['resolution']} resolution."}
    dropped = trace.get("dropped_top", [])
    for n, d in enumerate(dropped, 1):
        if d["key"] == key:
            return {"key": key, "status": "dropped", "score": d["score"], "dropped_rank": n,
                    "message": (f"{key} was a candidate (score {d['score']:.4f}, #{n} among dropped) "
                                f"but did not fit the {trace.get('budget')}-token budget "
                                f"or was outranked.")}
    st = trace.get("stats", {})
    floor = dropped[-1]["score"] if len(dropped) >= _DROPPED_TOP else None
    msg = (f"{key} is not among the selected items or the top {len(dropped)} dropped candidates; "
           "it was either not a candidate at all")
    if floor is not None:
        msg += f" or scored below {floor:.4f}"
    msg += "."
    return {"key": key, "status": "not_found", "score_upper_bound": floor,
            "n_candidates": st.get("n_candidates"), "message": msg}


# ------------------------------------------------------------ formatting
def format_trace(t: dict) -> str:
    lines = [f"Trace {t['id']}  ({t.get('ts')})",
             f"  source: {t.get('source')}   ctxforge {t.get('ctxforge_version')}   format: {t.get('format')}"]
    if t.get("query"):
        lines.append(f"  query: {t['query']}")
    if t.get("files"):
        lines.append(f"  files: {', '.join(t['files'])}")
    if t.get("diff"):
        parts = [f"{p}:" + ",".join(f"{a}-{b}" for a, b in r) for p, r in t["diff"].items()]
        lines.append(f"  diff: {'; '.join(parts)}")
    dur = t.get("duration_ms")
    lines.append(f"  tokens: {t.get('used_tokens')}/{t.get('budget')}"
                 + (f"   duration: {dur} ms" if dur is not None else ""))
    lines.append(f"  selected ({len(t.get('items', []))}):")
    for i in t.get("items", []):
        why = f"  [{'; '.join(i['reasons'])}]" if i.get("reasons") else ""
        lines.append(f"    {i['resolution']:<9} {i['tokens']:>6} tok  {i['score']:.4f}  {i['key']}{why}")
    if t.get("dropped_top"):
        lines.append(f"  top dropped ({len(t['dropped_top'])}):")
        for d in t["dropped_top"]:
            lines.append(f"    {d['score']:.4f}  {d['key']}")
    return "\n".join(lines)


def format_diff(d: dict) -> str:
    lines = [f"Trace diff {d['a']} -> {d['b']}",
             f"  tokens: {d['tokens_a']} -> {d['tokens_b']} ({d['token_delta']:+d})"
             + ("   (query changed)" if d.get("query_changed") else "")]
    lines.append(f"  added ({len(d['added'])}):")
    lines += [f"    + {i['key']} [{i['resolution']}, {i['tokens']} tok]" for i in d["added"]]
    lines.append(f"  removed ({len(d['removed'])}):")
    lines += [f"    - {i['key']} [{i['resolution']}, {i['tokens']} tok]" for i in d["removed"]]
    lines.append(f"  resolution changed ({len(d['changed'])}):")
    lines += [f"    ~ {c['key']}: {c['from']} -> {c['to']} ({c['tokens_from']} -> {c['tokens_to']} tok)"
              for c in d["changed"]]
    lines.append(f"  unchanged: {d['unchanged']}")
    return "\n".join(lines)
