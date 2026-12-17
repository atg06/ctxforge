"""High-level Python API (OZ-005).

    forge = Forge("path/to/repo")
    out = forge.pack(query="token budget knapsack", budget=4000, format="markdown")
    print(out.text)            # guaranteed: count_tokens(out.text) <= budget
"""
from __future__ import annotations

import dataclasses
import math
import os
import time
from dataclasses import dataclass, field
from typing import Iterable, Optional, Union

from . import __version__
from . import cache as _cache
from . import embed as _embed
from . import packages as _packages
from . import parser as _parser
from .models import EXTERNAL, Candidate, PackResult, RepoIndex, Resolution
from .packer import pack as _pack
from .rank import RankConfig, RankedItem, git_diff, rank as _rank, to_candidates
from .render import FORMATS, RenderMeta, items_from_pack, render
from .scanner import scan
from .tokens import get_tokenizer
from .trace import TraceStore

SEMANTIC_MODES = ("auto", "off", "builtin", "external")

DiffArg = Union[None, str, dict]


@dataclass
class PackOutput:
    text: str
    result: PackResult
    ranked: list[RankedItem]
    tokens: int = 0                       # real token count of ``text`` (same tokenizer)
    format: str = "markdown"
    candidates: list[Candidate] = field(default_factory=list)


@dataclass
class ExplainRow:
    rank: int
    key: str
    score: float
    resolution: str          # "full" | "signature" | "name" | "-" (not selected)
    tokens: int
    reasons: list[str]
    path: str = ""
    kind: str = ""
    lines: Optional[list] = None      # [start, end] (1-based) for symbols, None for whole files

    def to_dict(self) -> dict:
        """JSON-friendly row; ``resolution`` is None when the item was not selected."""
        return {"rank": self.rank, "key": self.key, "path": self.path, "kind": self.kind,
                "lines": self.lines, "score": round(self.score, 6),
                "resolution": None if self.resolution == "-" else self.resolution,
                "tokens": self.tokens, "reasons": list(self.reasons)}


@dataclass
class IndexInfo:
    files: int = 0
    scan_ms: float = 0.0
    index_ms: float = 0.0
    cache_used: bool = False
    cache_hits: int = 0
    cache_misses: int = 0
    cache_removed: int = 0
    cache_rebuilt: bool = False
    cache_error: Optional[str] = None


class Forge:
    def __init__(self, root: str = ".", backend: Optional[str] = None,
                 tokenizer: str = "auto", use_cache: bool = True,
                 semantic: str = "auto", embed_model: Optional[str] = None,
                 live: bool = False, trace: Optional[bool] = None) -> None:
        """``semantic``: ``auto`` | ``off`` | ``builtin`` | ``external`` (default ranking mode).
        ``live``: keep the index fresh with a background watcher (see :meth:`close`).
        ``trace``: None = follow ``CTXFORGE_TRACE``; True = record every pack; False = never."""
        self.root = os.path.abspath(root)
        if not os.path.isdir(self.root):
            raise NotADirectoryError(f"not a directory: {root}")
        if semantic not in SEMANTIC_MODES:
            raise ValueError(f"semantic must be one of {', '.join(SEMANTIC_MODES)}; got {semantic!r}")
        if live and not use_cache:
            raise ValueError("live=True requires use_cache=True (the watcher uses the index cache)")
        self.semantic = semantic
        self.embed_model = embed_model
        self.live = bool(live)
        self._live = None
        self.trace_store = TraceStore(self.root, enabled=trace)
        self.last_trace_id: Optional[str] = None
        self.trace_source = "api"
        self._pmap = None
        self._pmap_for: Optional[RepoIndex] = None
        self.backend = backend
        self.tokenizer_name = tokenizer
        self.tokenizer = get_tokenizer(tokenizer)
        self.use_cache = use_cache
        self._index: Optional[RepoIndex] = None
        self.info = IndexInfo()

    # ------------------------------------------------------------- indexing
    def index(self, refresh: bool = False) -> RepoIndex:
        """Scan the tree and build (or incrementally load) the symbol index."""
        if self.live:
            return self._live_index(refresh)
        if self._index is not None and not refresh:
            return self._index
        t0 = time.perf_counter()
        files = scan(self.root)
        t1 = time.perf_counter()
        info = IndexInfo(files=len(files), scan_ms=(t1 - t0) * 1000)
        idx = None
        if self.use_cache:
            try:
                idx, st = _cache.load_or_build(self.root, files, self.backend)
                info.cache_used = True
                info.cache_hits, info.cache_misses = st.hits, st.misses
                info.cache_removed, info.cache_rebuilt = st.removed, st.rebuilt
            except Exception as e:  # read-only dir, corrupt db, ... -> uncached
                info.cache_error = f"{type(e).__name__}: {e}"
                idx = None
        if idx is None:
            idx = _parser.build_index(self.root, files, self.backend)
        info.index_ms = (time.perf_counter() - t1) * 1000
        self.info = info
        self._index = idx
        return idx

    def _live_index(self, refresh: bool) -> RepoIndex:
        from .watch import LiveIndex
        if self._live is None:
            t0 = time.perf_counter()
            self._live = LiveIndex(self.root, backend=self.backend).start()
            idx = self._live.get()
            self.info = IndexInfo(files=len(idx.files), index_ms=(time.perf_counter() - t0) * 1000,
                                  cache_used=True)
        elif refresh:
            self._live.refresh()
        idx = self._live.get()
        self.info.files = len(idx.files)
        self._index = idx
        return idx

    @property
    def live_index(self):
        """The underlying :class:`watch.LiveIndex` (None unless ``live=True`` and started)."""
        return self._live

    def sync(self) -> bool:
        """live mode: make edits made right now visible without waiting for the
        watcher's debounce. Returns True if the index was refreshed."""
        if self._live is None:
            return False
        w = self._live.watcher
        if w._scanner.snapshot() != w._baseline:
            self._live.refresh()
            return True
        return False

    def close(self) -> None:
        """Stop the background watcher (no-op unless ``live=True``). Idempotent."""
        if self._live is not None:
            self._live.stop()
            self._live = None

    def __enter__(self) -> "Forge":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self) -> None:  # best effort: never leave a polling thread behind
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass

    # ------------------------------------------------------------- packages
    def packages(self) -> "_packages.PackageMap":
        """Monorepo package map, detected once per index snapshot."""
        idx = self.index()
        if self._pmap is None or self._pmap_for is not idx:
            self._pmap = _packages.detect_packages(self.root, list(idx.files))
            self._pmap_for = idx
        return self._pmap

    # -------------------------------------------------------------- ranking
    def _norm_files(self, files: Optional[Iterable[str]]) -> Optional[list[str]]:
        if not files:
            return None
        out = []
        for f in files:
            f = str(f)
            if os.path.isabs(f):
                try:
                    f = os.path.relpath(f, self.root)
                except ValueError:   # Windows: different drive
                    continue
            out.append(f.replace("\\", "/"))
        return out

    def _resolve_diff(self, diff: DiffArg) -> Union[str, dict, None]:
        if diff is None or diff == "":
            return None
        if isinstance(diff, dict):
            return diff
        if diff == "git":
            return git_diff(self.root)
        if diff.startswith("git:"):
            return git_diff(self.root, diff[4:] or None)
        return diff

    def _prepare_config(self, config: Optional[RankConfig], budget: Optional[int],
                        semantic: Optional[str], package: Optional[str]) -> RankConfig:
        """Default config for this Forge (semantic mode, embed model, package map).
        An explicit ``config`` is respected; only its unset ``package_map`` is filled in."""
        sem = semantic or self.semantic
        if sem not in SEMANTIC_MODES:
            raise ValueError(f"semantic must be one of {', '.join(SEMANTIC_MODES)}; got {sem!r}")
        if config is None:
            cfg = RankConfig(semantic=sem, embed_model=self.embed_model)
            if budget is not None:
                cfg = dataclasses.replace(cfg, limit=max(300, min(3000, budget // 12)))
        else:
            cfg = config
            if semantic:
                cfg = dataclasses.replace(cfg, semantic=semantic)
        if cfg.package_map is None:
            pm = self.packages()
            if pm.is_monorepo:
                cfg = dataclasses.replace(cfg, package_map=pm)
        if package:
            pm = cfg.package_map
            if pm is None or pm.resolve_name(package) is None:
                known = ", ".join(p.name for p in self.packages().packages)
                raise ValueError(f"unknown package {package!r} ({'detected: ' + known if known else 'none detected'})")
            cfg = dataclasses.replace(cfg, package=package)
        return cfg

    def rank(self, query: Optional[str] = None, files: Optional[Iterable[str]] = None,
             diff: DiffArg = None, config: Optional[RankConfig] = None,
             semantic: Optional[str] = None, package: Optional[str] = None) -> list[RankedItem]:
        cfg = self._prepare_config(config, None, semantic, package)
        return _rank(self.index(), query=query, files=self._norm_files(files),
                     diff=self._resolve_diff(diff), config=cfg)

    # -------------------------------------------------------------- packing
    def _pack_candidates(self, cands: list[Candidate], budget: int, fmt: str,
                         meta: RenderMeta) -> tuple[str, PackResult, int]:
        if fmt not in FORMATS:
            raise ValueError(f"unknown format {fmt!r}; choose one of {', '.join(FORMATS)}")
        index = self.index()
        count = self.tokenizer.count
        budget = int(budget)

        def text_of(res: PackResult) -> str:
            return render(items_from_pack(index, res.items), fmt, meta)

        header_text = render([], fmt, meta)
        header_cost = count(header_text)
        if budget <= 0 or header_cost > budget:
            empty = PackResult(items=[], budget=max(budget, 0), used_tokens=0, dropped=list(cands),
                               stats={"candidates": len(cands), "selected": 0, "dropped": len(cands),
                                      "resolutions": {r.name: 0 for r in Resolution},
                                      "budget": budget, "header_tokens": header_cost,
                                      "content_tokens": 0, "usage_ratio": 0.0, "header_exceeds_budget": True})
            return "", empty, 0

        overhead = self._overhead(cands, fmt, meta, header_cost)
        slack = 0
        res = None
        text = ""
        n = 0
        best = None                       # (tokens, res, text, overhead): best render within budget
        tried: set[int] = set()
        ovh = overhead
        # Calibrate the per-item wrapper cost against the real render: the gap
        # between rendered tokens and the packer's own accounting, spread over
        # the selected items, is the true overhead error.
        for _ in range(3):                 # cheap calibration passes (greedy only)
            r = _pack(cands, budget, overhead_per_item=ovh, header_tokens=header_cost, improve=False)
            k = count(text_of(r))
            nxt = max(0, math.ceil(ovh + (k - r.used_tokens) / max(1, len(r.items))))
            if nxt == ovh:
                break
            ovh = nxt
        for attempt in range(6):
            tried.add(ovh)
            r = _pack(cands, budget, overhead_per_item=ovh, header_tokens=header_cost)
            t = text_of(r)
            k = count(t)
            if k <= budget and (best is None or k > best[0]):
                best = (k, r, t, ovh)
            sel = max(1, len(r.items))
            real = ovh + (k - r.used_tokens) / sel
            if k > budget:
                nxt = max(ovh + 1, math.ceil(real))
            elif k >= 0.95 * budget:
                break
            else:
                nxt = max(0, int(math.floor(real)))
                if nxt >= ovh or nxt in tried:
                    break
            if nxt in tried:
                break
            ovh = nxt
        if best is not None:
            n, res, text, overhead = best
        else:
            res = r
            n = k
            text = t
            for attempt in range(24):      # header slack fallback (rare)
                res = _pack(cands, budget, overhead_per_item=overhead + 2 * attempt,
                            header_tokens=header_cost + slack)
                text = text_of(res)
                n = count(text)
                if n <= budget:
                    break
                slack += max(1, n - budget)
            else:
                # guaranteed fallback: drop the lowest-score items one by one
                items = sorted(res.items, key=lambda t_: t_[0].score)
                while items and n > budget:
                    items.pop(0)
                    res.items = sorted(items, key=lambda t_: (t_[0].path, t_[0].key))
                    text = text_of(res)
                    n = count(text)
                if n > budget:
                    res.items, text, n = [], header_text, header_cost
        assert n <= budget, "render exceeded the token budget"
        res.stats["packer_used_tokens"] = res.used_tokens
        res.stats["render_slack"] = slack
        res.stats["overhead_per_item"] = overhead
        res.used_tokens = n
        res.stats["usage_ratio"] = n / budget if budget else 0.0
        chosen = {id(c) for c, _ in res.items}
        res.dropped = [c for c in cands if id(c) not in chosen]
        res.stats["selected"] = len(res.items)
        res.stats["dropped"] = len(res.dropped)
        dist = {r.name: 0 for r in Resolution}
        for _, r in res.items:
            dist[r.name] += 1
        res.stats["resolutions"] = dist
        return text, res, n

    def _overhead(self, cands: list[Candidate], fmt: str, meta: RenderMeta, header_cost: int) -> int:
        """Estimate per-item wrapper cost by rendering a sample of the real
        candidates (at SIGNATURE) and comparing with their summed text costs;
        the packer loop later recalibrates against the full render."""
        if not cands:
            return 0
        count = self.tokenizer.count
        pool = [c for c in cands[:80] if Resolution.SIGNATURE in c.texts and c.symbol_id]
        if len(pool) < 4:
            pool = [c for c in cands[:80] if Resolution.SIGNATURE in c.texts]
        if not pool:
            return 0
        step = max(1, len(pool) // 12)
        sample = pool[::step][:12]
        its = items_from_pack(self.index(), [(c, Resolution.SIGNATURE) for c in sample])
        total = count(render(its, fmt, meta))
        body = sum(c.costs.get(Resolution.SIGNATURE, 0) for c in sample)
        return max(0, int((total - header_cost - body) / len(sample)))

    def pack(self, query: Optional[str] = None, files: Optional[Iterable[str]] = None,
             diff: DiffArg = None, budget: int = 8000, format: str = "markdown",
             config: Optional[RankConfig] = None, semantic: Optional[str] = None,
             package: Optional[str] = None, source: Optional[str] = None) -> PackOutput:
        t0 = time.perf_counter()
        rdiff = self._resolve_diff(diff)
        cfg = self._prepare_config(config, int(budget) if config is None else None, semantic, package)
        ranked = self.rank(query, files, rdiff, cfg)
        cands = to_candidates(self.index(), ranked, self.tokenizer, budget=int(budget))
        meta = RenderMeta(query=query, budget=int(budget))
        text, res, n = self._pack_candidates(cands, budget, format, meta)
        out = PackOutput(text=text, result=res, ranked=ranked, tokens=n, format=format,
                         candidates=cands)
        self._record(out, source, query=query, files=self._norm_files(files), diff=rdiff,
                     budget=int(budget), format=format, t0=t0, package=package, semantic=cfg.semantic)
        return out

    def _record(self, out: PackOutput, source: Optional[str], *, query, files, diff, budget, format,
                t0: float, package: Optional[str] = None, semantic: Optional[str] = None) -> None:
        self.last_trace_id = None
        if not self.trace_store.enabled:
            return
        extra = {k: v for k, v in (("package", package), ("semantic", semantic)) if v}
        try:
            self.last_trace_id = self.trace_store.record(
                out, source=source or self.trace_source, query=query, files=files, diff_summary=diff,
                budget=budget, format=format, duration_ms=(time.perf_counter() - t0) * 1000, extra=extra)
        except Exception:  # noqa: BLE001 - tracing must never break a pack
            self.last_trace_id = None

    def repo_map(self, budget: int = 2000, format: str = "markdown", semantic: Optional[str] = None,
                 package: Optional[str] = None, source: Optional[str] = None) -> PackOutput:
        """Query-less global importance map; signatures only (no bodies)."""
        t0 = time.perf_counter()
        cfg = self._prepare_config(None, int(budget), semantic, package)
        ranked = _rank(self.index(), config=cfg)
        cands = to_candidates(self.index(), ranked, self.tokenizer)
        kept: list[Candidate] = []
        for c in cands:
            if c.symbol_id is None and c.children:
                continue   # file candidate whose symbols are listed separately
            c.texts.pop(Resolution.FULL, None)
            c.costs.pop(Resolution.FULL, None)
            c.children = []
            c.parent_key = None
            kept.append(c)
        meta = RenderMeta(budget=int(budget), title="ctxforge repository map", mode="map")
        text, res, n = self._pack_candidates(kept, budget, format, meta)
        out = PackOutput(text=text, result=res, ranked=ranked, tokens=n, format=format,
                         candidates=kept)
        self._record(out, source, query=None, files=None, diff=None, budget=int(budget),
                     format=format, t0=t0, package=package, semantic=cfg.semantic)
        return out

    # -------------------------------------------------------------- explain
    def explain(self, query: Optional[str] = None, files: Optional[Iterable[str]] = None,
                diff: DiffArg = None, budget: int = 8000, top: int = 30,
                config: Optional[RankConfig] = None, semantic: Optional[str] = None,
                package: Optional[str] = None, as_dict: bool = False,
                source: Optional[str] = None) -> Union[list[ExplainRow], dict]:
        """Ranking table of the top candidates. With ``as_dict=True`` returns a
        JSON-friendly dict ``{"ctxforge", "mode": "explain", "query", "budget",
        "used_tokens", "rows": [...]}``; unselected rows have ``resolution`` None."""
        out = self.pack(query, files, diff, budget, "markdown", config, semantic, package, source)
        chosen = {c.key: r for c, r in out.result.items}
        sym = self.index().symbol_by_id()
        rows: list[ExplainRow] = []
        for i, c in enumerate(sorted(out.candidates, key=lambda c: (-c.score, c.key)), 1):
            r = chosen.get(c.key)
            sy = sym.get(c.symbol_id) if c.symbol_id else None
            rows.append(ExplainRow(
                rank=i, key=c.key, score=c.score,
                resolution=r.name.lower() if r is not None else "-",
                tokens=c.costs.get(r, 0) if r is not None else 0,
                reasons=list(c.reasons), path=c.path, kind=sy.kind if sy else "file",
                lines=[sy.start_line, sy.end_line] if sy else None))
        rows = rows[:top] if top else rows
        if not as_dict:
            return rows
        return {"ctxforge": __version__, "mode": "explain", "query": query, "budget": int(budget),
                "used_tokens": out.tokens, "selected": out.result.stats.get("selected", 0),
                "candidates": out.result.stats.get("candidates", 0),
                "rows": [r.to_dict() for r in rows]}

    # ---------------------------------------------------------------- stats
    def semantic_status(self) -> dict:
        """Which embedding would be used, without loading any external model."""
        from importlib.util import find_spec
        ext = [m for m in ("fastembed", "sentence_transformers") if find_spec(m) is not None]
        st = {"mode": self.semantic, "builtin_backend": _embed.backend_name(),
              "external_packages": ext, "embed_model": self.embed_model or _embed.DEFAULT_EXTERNAL_MODEL}
        if self.semantic == "off":
            st["active"] = "off"
        elif self.semantic == "external":
            st["active"] = "external" if ext else "builtin (external unavailable)"
        else:
            st["active"] = "builtin"
        return st

    def stats(self) -> dict:
        idx = self.index()
        langs: dict[str, dict[str, int]] = {}
        for fi in idx.files.values():
            d = langs.setdefault(fi.file.language or "unknown", {"files": 0, "symbols": 0})
            d["files"] += 1
            d["symbols"] += len(fi.symbols)
        ranked = _rank(idx, config=dataclasses.replace(RankConfig(), limit=None))
        central = [{"id": r.key, "score": round(r.score, 4)} for r in ranked if r.is_symbol][:10]
        inf = self.info
        refs = {"total": 0, "resolved": 0, "external": 0}
        for fi in idx.files.values():
            for r in fi.references:
                refs["total"] += 1
                if r.resolved == EXTERNAL:
                    refs["external"] += 1
                elif r.resolved:
                    refs["resolved"] += 1
        refs["ratio"] = round(refs["resolved"] / refs["total"], 4) if refs["total"] else 0.0
        pm = self.packages()
        return {
            "version": __version__,
            "root": self.root,
            "files": len(idx.files),
            "symbols": sum(len(f.symbols) for f in idx.files.values()),
            "languages": dict(sorted(langs.items(), key=lambda kv: (-kv[1]["files"], kv[0]))),
            "cache": {"enabled": self.use_cache, "used": inf.cache_used, "hits": inf.cache_hits,
                      "misses": inf.cache_misses, "removed": inf.cache_removed,
                      "rebuilt": inf.cache_rebuilt, "error": inf.cache_error},
            "timing_ms": {"scan": round(inf.scan_ms, 1), "index": round(inf.index_ms, 1)},
            "backend": _cache.effective_backend(self.backend),
            "tokenizer": getattr(self.tokenizer, "name", self.tokenizer_name),
            "packages": {"count": len(pm), "monorepo": pm.is_monorepo,
                         "names": [p.name for p in pm.packages][:50]},
            "references": refs,
            "semantic": self.semantic_status(),
            "live": self.live,
            "tracing": self.trace_store.enabled,
            "most_central": central,
        }
