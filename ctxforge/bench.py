"""Benchmark harness (OZ-012): retrieval quality of ctxforge rankers and packer.

Dataset: ``cases.jsonl``, one JSON object per line::

    {"id": "...", "repo": "<path>|stdlib:email,json", "query": "...", "files": [...],
     "diff": "..." | {path: [[start, end]]}, "diff_symbols": ["path::qualname"], "gold": ["path" | "path::qualname", ...], "budget": 4000,
     "kind": "lexical|semantic|structural"}

Metrics (macro-averaged over cases): recall@1/5/10/20, MRR, nDCG@10, budget
recall (share of gold packed as FULL or SIGNATURE under the token budget) and
mean latency. Everything is deterministic (no randomness).

    python -m ctxforge.bench benchmarks/stdlib/cases.jsonl [--ablation]
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import math
import os
import shutil
import sys
import sysconfig
import tempfile
import time
from contextlib import ExitStack
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional, Sequence, Union

from .models import Resolution
from .rank import RankConfig

KS = (1, 5, 10, 20)
NDCG_K = 10
DEFAULT_BUDGET = 4000
RANK_DEPTH = 100
KINDS = ("lexical", "semantic", "structural")
_SKIP_DIRS = {"__pycache__", "test", "tests", "idle_test", "site-packages"}

# A ranker is a RankConfig or a callable ``(forge, case) -> ordered list of keys``
# (the latter lets future retrievers be benchmarked without budget metrics).
Ranker = Union[RankConfig, Callable]


# ================================================================== dataset
@dataclass
class Case:
    id: str
    repo: str
    gold: list[str]
    query: Optional[str] = None
    files: list[str] = field(default_factory=list)
    diff: Union[None, str, dict] = None
    budget: Optional[int] = None
    kind: str = "lexical"
    meta: dict = field(default_factory=dict)

    @staticmethod
    def from_dict(d: dict) -> "Case":
        for req in ("id", "repo", "gold"):
            if req not in d:
                raise ValueError(f"case missing required field {req!r}: {d!r}")
        gold = d["gold"]
        if isinstance(gold, str):
            gold = [gold]
        if not gold:
            raise ValueError(f"case {d['id']!r} has empty gold")
        known = {"id", "repo", "gold", "query", "files", "diff", "budget", "kind"}
        return Case(id=str(d["id"]), repo=str(d["repo"]), gold=[norm_key(g) for g in gold],
                    query=d.get("query"), files=list(d.get("files") or []), diff=d.get("diff"),
                    budget=d.get("budget"), kind=d.get("kind") or "lexical",
                    meta={k: v for k, v in d.items() if k not in known})


def load_cases(path: str) -> list[Case]:
    cases: list[Case] = []
    seen: set[str] = set()
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                c = Case.from_dict(json.loads(line))
            except (ValueError, json.JSONDecodeError) as e:
                raise ValueError(f"{path}:{n}: {e}") from e
            if c.id in seen:
                raise ValueError(f"{path}:{n}: duplicate case id {c.id!r}")
            seen.add(c.id)
            cases.append(c)
    return cases


def norm_key(k: str) -> str:
    k = str(k).replace("\\", "/")
    while k.startswith("./"):
        k = k[2:]
    return k


# ============================================================ gold matching
def key_path(key: str) -> str:
    return key.split("::", 1)[0]


def match_gold(gold: str, item_key: str, file_match: str = "any") -> bool:
    """Does ``item_key`` (a file path or ``path::qualname``) satisfy ``gold``?

    Symbol gold: exact key equality. File gold: the file itself, and (with
    ``file_match="any"``) any symbol inside it; ``"exact"`` accepts only the
    file item itself.
    """
    if "::" in gold:
        return item_key == gold
    if item_key == gold:
        return True
    return file_match == "any" and "::" in item_key and key_path(item_key) == gold


def first_ranks(ranked_keys: Sequence[str], gold: Sequence[str],
                file_match: str = "any") -> list[Optional[int]]:
    """1-based rank of the first item satisfying each gold key (None if absent)."""
    out: list[Optional[int]] = []
    for g in gold:
        r = None
        for i, k in enumerate(ranked_keys, 1):
            if match_gold(g, k, file_match):
                r = i
                break
        out.append(r)
    return out


# =================================================================== metrics
def recall_at_k(ranks: Sequence[Optional[int]], k: int) -> float:
    if not ranks:
        return 0.0
    return sum(1 for r in ranks if r is not None and r <= k) / len(ranks)


def reciprocal_rank(ranks: Sequence[Optional[int]]) -> float:
    hits = [r for r in ranks if r is not None]
    return 1.0 / min(hits) if hits else 0.0


def ndcg_at_k(ranks: Sequence[Optional[int]], k: int = NDCG_K) -> float:
    """Binary-relevance nDCG. An item is relevant (gain 1) if it is the first
    match of at least one gold key; the ideal ranking places min(|gold|, k)
    relevant items on top, so the value never exceeds 1."""
    if not ranks:
        return 0.0
    positions = {r for r in ranks if r is not None and r <= k}
    dcg = sum(1.0 / math.log2(p + 1) for p in positions)
    ideal = sum(1.0 / math.log2(i + 2) for i in range(min(len(ranks), k)))
    return dcg / ideal if ideal else 0.0


def budget_recall(covered_keys: Iterable[str], gold: Sequence[str], file_match: str = "any") -> float:
    keys = list(covered_keys)
    if not gold:
        return 0.0
    return sum(1 for g in gold if any(match_gold(g, k, file_match) for k in keys)) / len(gold)


def case_metrics(ranked_keys: Sequence[str], gold: Sequence[str], file_match: str = "any",
                 covered_keys: Optional[Iterable[str]] = None) -> dict:
    ranks = first_ranks(ranked_keys, gold, file_match)
    m = {f"recall@{k}": recall_at_k(ranks, k) for k in KS}
    m["mrr"] = reciprocal_rank(ranks)
    m[f"ndcg@{NDCG_K}"] = ndcg_at_k(ranks, NDCG_K)
    if covered_keys is not None:
        m["budget_recall"] = budget_recall(covered_keys, gold, file_match)
    return m


METRIC_NAMES = [f"recall@{k}" for k in KS] + ["mrr", f"ndcg@{NDCG_K}", "budget_recall"]


def _mean(vals: Sequence[float]) -> Optional[float]:
    return sum(vals) / len(vals) if vals else None


def aggregate(rows: Sequence["CaseResult"]) -> dict:
    out: dict = {"cases": len(rows)}
    for name in METRIC_NAMES:
        out[name] = _mean([r.metrics[name] for r in rows if name in r.metrics])
    out["mean_ms"] = _mean([r.ms for r in rows])
    return out


# ================================================================= repo prep
def stdlib_modules(spec: str) -> list[str]:
    names = [n.strip() for n in spec.replace("+", ",").split(",") if n.strip()]
    if not names:
        raise ValueError(f"empty stdlib spec: stdlib:{spec}")
    return names


def copy_stdlib(names: Sequence[str], dest: str) -> None:
    """Copy pure-Python stdlib packages/modules into ``dest`` (tests excluded)."""
    lib = sysconfig.get_paths()["stdlib"]
    for n in names:
        if os.sep in n or "/" in n or n.startswith("."):
            raise ValueError(f"bad stdlib module name {n!r}")
        pkg, mod = os.path.join(lib, n), os.path.join(lib, n + ".py")
        if os.path.isdir(pkg):
            shutil.copytree(pkg, os.path.join(dest, n), dirs_exist_ok=True,
                            ignore=lambda d, files: [f for f in files if f in _SKIP_DIRS or f.endswith(".pyc")])
        elif os.path.isfile(mod):
            shutil.copy2(mod, os.path.join(dest, n + ".py"))
        else:
            raise FileNotFoundError(f"stdlib module {n!r} not found under {lib}")


def resolve_repo(spec: str, bases: Sequence[str], stack: ExitStack) -> str:
    if spec.startswith("stdlib:"):
        tmp = stack.enter_context(tempfile.TemporaryDirectory(prefix="ctxforge-stdlib-"))
        copy_stdlib(stdlib_modules(spec[len("stdlib:"):]), tmp)
        return tmp
    if os.path.isabs(spec):
        cands = [spec]
    else:
        cands = [os.path.join(b, spec) for b in bases] + [os.path.abspath(spec)]
    for c in cands:
        if os.path.isdir(c):
            return os.path.abspath(c)
    raise FileNotFoundError(f"repo {spec!r} not found (tried {', '.join(cands)})")


# ================================================================== reports
@dataclass
class CaseResult:
    id: str
    kind: str
    metrics: dict
    ms: float
    first_ranks: list
    gold: list
    missing_gold: list = field(default_factory=list)
    error: Optional[str] = None


@dataclass
class RankerResult:
    name: str
    overall: dict
    by_kind: dict
    cases: list


@dataclass
class BenchReport:
    cases_path: str
    n_cases: int
    file_match: str
    budget: int
    results: list[RankerResult]
    index_info: dict = field(default_factory=dict)

    def get(self, name: str) -> RankerResult:
        for r in self.results:
            if r.name == name:
                return r
        raise KeyError(name)

    def to_dict(self, timings: bool = True) -> dict:
        def scrub(d: dict) -> dict:
            if timings:
                return d
            return {k: v for k, v in d.items() if k != "mean_ms"}
        return {
            "cases_path": self.cases_path, "n_cases": self.n_cases, "file_match": self.file_match,
            "budget": self.budget, "index": self.index_info,
            "rankers": [{
                "name": r.name, "overall": scrub(r.overall),
                "by_kind": {k: scrub(v) for k, v in r.by_kind.items()},
                "cases": [{"id": c.id, "kind": c.kind, "metrics": c.metrics,
                           **({"ms": round(c.ms, 2)} if timings else {}),
                           "first_ranks": c.first_ranks, "missing_gold": c.missing_gold,
                           **({"error": c.error} if c.error else {})} for c in r.cases],
            } for r in self.results],
        }

    def to_json(self, timings: bool = True, indent: int = 2) -> str:
        return json.dumps(self.to_dict(timings), indent=indent, sort_keys=True, ensure_ascii=False)

    def to_markdown(self) -> str:
        lines = [f"# ctxforge benchmark: `{self.cases_path}`", "",
                 f"{self.n_cases} cases, gold match `{self.file_match}`, pack budget {self.budget} tokens.", ""]
        head = ["R@1", "R@5", "R@10", "R@20", "MRR", "nDCG@10", "BudgetR", "ms/case"]

        def row(label: str, a: dict) -> str:
            cells = [_fmt(a.get(n)) for n in METRIC_NAMES] + [_fmt(a.get("mean_ms"), 1)]
            return f"| {label} | {a.get('cases', 0)} | " + " | ".join(cells) + " |"

        def table(first: str, rows: list[tuple[str, dict]]) -> list[str]:
            out = [f"| {first} | n | " + " | ".join(head) + " |",
                   "|---|---|" + "---|" * len(head)]
            return out + [row(lbl, a) for lbl, a in rows]

        lines += ["## Overall", ""] + table("ranker", [(r.name, r.overall) for r in self.results]) + [""]
        kinds = sorted({k for r in self.results for k in r.by_kind}, key=_kind_order)
        for kind in kinds:
            rows = [(r.name, r.by_kind[kind]) for r in self.results if kind in r.by_kind]
            lines += [f"## kind = {kind}", ""] + table("ranker", rows) + [""]
        bad = [(r.name, c) for r in self.results[:1] for c in r.cases if c.missing_gold or c.error]
        if bad:
            lines += ["## Problem cases", ""]
            for _, c in bad:
                lines.append(f"- `{c.id}`: " + (c.error or f"gold missing from index: {c.missing_gold}"))
            lines.append("")
        return "\n".join(lines)


def _kind_order(k: str) -> tuple:
    return (KINDS.index(k) if k in KINDS else len(KINDS), k)


def _fmt(v: Optional[float], digits: int = 3) -> str:
    return "-" if v is None else f"{v:.{digits}f}"


# ================================================================== running
def default_rankers(base: Optional[RankConfig] = None) -> dict[str, RankConfig]:
    """Ablation set: hybrid vs BM25-only vs PPR-only vs structure-only.
    Note PPR is seeded from BM25 hits, so ``ppr`` still sees the query."""
    base = base or RankConfig()
    rep = dataclasses.replace
    return {
        "hybrid": base,
        "bm25": rep(base, alpha=0.0, beta=1.0, gamma=0.0),
        "ppr": rep(base, alpha=1.0, beta=0.0, gamma=0.0),
        "bm25+struct": rep(base, alpha=0.0, beta=0.7, gamma=0.3),
        "struct": rep(base, alpha=0.0, beta=0.0, gamma=1.0),
    }


def validate_cases(cases: Sequence[Case], cases_path: str = ".", file_match: str = "any") -> dict[str, list[str]]:
    """Return ``{case_id: [gold keys not present in the repo index]}`` (empty if all fine)."""
    from .api import Forge
    missing: dict[str, list[str]] = {}
    bases = _bases(cases_path)
    with ExitStack() as stack:
        forges: dict[str, Forge] = {}
        for c in cases:
            f = _forge_for(c.repo, bases, stack, forges)
            bad = _missing_gold(f, c.gold)
            if bad:
                missing[c.id] = bad
    return missing


def _bases(cases_path: str) -> list[str]:
    d = os.path.dirname(os.path.abspath(cases_path))
    return [d, os.path.dirname(d)]


def _forge_for(spec: str, bases: Sequence[str], stack: ExitStack, cache: dict):
    from .api import Forge
    f = cache.get(spec)
    if f is None:
        root = resolve_repo(spec, bases, stack)
        f = cache[spec] = Forge(root, use_cache=False)
        f.index()
    return f


def _missing_gold(forge, gold: Sequence[str]) -> list[str]:
    idx = forge.index()
    paths = set(idx.files)
    syms = {s.id for s in idx.iter_symbols()}
    return [g for g in gold if (g not in syms if "::" in g else g not in paths)]


def _covered_keys(out) -> list[str]:
    """Keys carried by packed items at FULL or SIGNATURE (a FULL container also
    carries the bodies of its contained candidates)."""
    by_key = {c.key: c for c in out.candidates}
    covered: list[str] = []
    seen: set[str] = set()

    def add_children(c, depth=0):
        for ck in c.children:
            if ck in seen:
                continue
            seen.add(ck)
            covered.append(ck)
            if ck in by_key and depth < 8:
                add_children(by_key[ck], depth + 1)

    for c, res in out.result.items:
        if res >= Resolution.SIGNATURE:
            if c.key not in seen:
                seen.add(c.key)
                covered.append(c.key)
            if res == Resolution.FULL:
                add_children(c)
    return covered


def _diff_from_symbols(forge, case: Case) -> Optional[dict]:
    """Version-stable synthetic diff: ``"diff_symbols": ["path::qualname"]`` becomes
    ``{path: [(start, end)]}`` covering the symbols' current line ranges."""
    syms = case.meta.get("diff_symbols")
    if not syms:
        return None
    by_id = forge.index().symbol_by_id()
    out: dict = {}
    for sid in syms:
        s = by_id.get(norm_key(sid))
        if s is not None:
            out.setdefault(s.path, []).append((s.start_line, s.end_line))
    return out or None


def run_case(forge, case: Case, ranker: Ranker, budget: int, file_match: str = "any",
             depth: int = RANK_DEPTH) -> CaseResult:
    t0 = time.perf_counter()
    covered = None
    error = None
    try:
        if callable(ranker) and not isinstance(ranker, RankConfig):
            keys = [str(k) for k in ranker(forge, case)]
        else:
            b = int(case.budget or budget)
            diff = case.diff if case.diff else _diff_from_symbols(forge, case)
            lim = max(depth, 300, min(3000, b // 12))
            cfg = dataclasses.replace(ranker, limit=lim)
            out = forge.pack(case.query, case.files or None, diff, b, "markdown", cfg)
            keys = [r.key for r in out.ranked]
            covered = _covered_keys(out)
    except Exception as e:  # a failing case counts as zero, never aborts the run
        keys, error = [], f"{type(e).__name__}: {e}"
    ms = (time.perf_counter() - t0) * 1000
    m = case_metrics(keys, case.gold, file_match, covered if covered is not None else
                     ([] if error else None))
    return CaseResult(id=case.id, kind=case.kind, metrics=m, ms=ms,
                      first_ranks=first_ranks(keys, case.gold, file_match), gold=list(case.gold),
                      error=error)


def _normalize_rankers(rankers, config: Optional[RankConfig]) -> list[tuple[str, Ranker]]:
    if rankers is None:
        return [("hybrid", config or RankConfig())]
    if isinstance(rankers, RankConfig) or callable(rankers):
        return [("ranker", rankers)]
    if isinstance(rankers, dict):
        return list(rankers.items())
    return [(n, r) for n, r in rankers]


def run_benchmark(cases_path: str, config: Optional[RankConfig] = None,
                  rankers: Union[None, dict, Sequence[tuple]] = None, budget: int = DEFAULT_BUDGET,
                  file_match: str = "any", cases: Optional[Sequence[Case]] = None) -> BenchReport:
    """Run all cases of ``cases_path`` against each ranker; return a :class:`BenchReport`.

    ``config``: RankConfig used when ``rankers`` is None (single "hybrid" run).
    ``rankers``: ``{name: RankConfig | callable(forge, case) -> keys}`` for ablations
    (see :func:`default_rankers`). ``file_match``: ``"any"`` (a file gold is satisfied
    by the file or any symbol in it) or ``"exact"``.
    """
    if file_match not in ("any", "exact"):
        raise ValueError("file_match must be 'any' or 'exact'")
    cs = list(cases) if cases is not None else load_cases(cases_path)
    named = _normalize_rankers(rankers, config)
    bases = _bases(cases_path)
    results: list[RankerResult] = []
    info: dict = {}
    with ExitStack() as stack:
        forges: dict = {}
        prepared = []
        for c in cs:
            f = _forge_for(c.repo, bases, stack, forges)
            prepared.append((c, f, _missing_gold(f, c.gold)))
        info = {spec: {"files": len(f.index().files),
                       "symbols": sum(len(x.symbols) for x in f.index().files.values())}
                for spec, f in forges.items()}
        for name, rk in named:
            rows = []
            for c, f, missing in prepared:
                r = run_case(f, c, rk, budget, file_match)
                r.missing_gold = missing
                rows.append(r)
            by_kind = {}
            for kind in sorted({r.kind for r in rows}, key=_kind_order):
                by_kind[kind] = aggregate([r for r in rows if r.kind == kind])
            results.append(RankerResult(name=name, overall=aggregate(rows), by_kind=by_kind, cases=rows))
    return BenchReport(cases_path=cases_path, n_cases=len(cs), file_match=file_match, budget=budget,
                       results=results, index_info=info)


# ======================================================================= CLI
def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m ctxforge.bench",
                                 description="Run a ctxforge retrieval benchmark (cases.jsonl).")
    ap.add_argument("cases", help="path to cases.jsonl")
    ap.add_argument("--ablation", action="store_true", help="compare hybrid / bm25 / ppr / struct variants")
    ap.add_argument("--budget", type=int, default=DEFAULT_BUDGET, help="default pack budget in tokens")
    ap.add_argument("--file-match", choices=("any", "exact"), default="any")
    ap.add_argument("--json", metavar="PATH", help="write the JSON report here")
    ap.add_argument("--md", metavar="PATH", help="write the markdown report here")
    ap.add_argument("--validate", action="store_true", help="only check that every gold key exists in the index")
    args = ap.parse_args(argv)

    if args.validate:
        missing = validate_cases(load_cases(args.cases), args.cases, args.file_match)
        for cid, keys in missing.items():
            print(f"{cid}: missing {keys}")
        print(f"{len(missing)} case(s) with missing gold")
        return 1 if missing else 0

    report = run_benchmark(args.cases, rankers=default_rankers() if args.ablation else None,
                           budget=args.budget, file_match=args.file_match)
    md = report.to_markdown()
    print(md)
    if args.md:
        with open(args.md, "w", encoding="utf-8") as fh:
            fh.write(md + "\n")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            fh.write(report.to_json() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
