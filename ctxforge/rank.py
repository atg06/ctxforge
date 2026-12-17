"""Relevance ranking (OZ-003): tokenisation, BM25, personalised PageRank, diff seeds.

``rank(index, query, files, diff)`` returns :class:`RankedItem` objects (files and
symbols, best first) with human-readable ``reasons``; ``to_candidates`` turns them
into packer-ready :class:`~ctxforge.models.Candidate` objects. Pure Python.
"""
from __future__ import annotations

import math
import re
import threading
from functools import lru_cache
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Optional, Union

from . import embed as _embed
from . import lexicon as _lexicon
from .graph import RepoGraph, STRUCTURAL_KINDS, GraphWeights, build_graph
from .models import Candidate, RepoIndex, Resolution, SourceFile, Symbol

# ============================================================== tokenisation
STOPWORDS = frozenset("""
a an and are as at be but by for from has have if in into is it its of on or that the this
to was were will with not no do does did can could should would than then so such there their
they them these those we you your i he she his her our out up down over under about also any all
self cls def return none true false null nil int str bool float list dict set tuple void string
import export from class function const var let new args kwargs arg kwarg init main fn func pub
public private protected static final async await yield pass elif else try except catch finally
throw raise while when where which who what how
""".split())

_CAMEL1 = re.compile(r"([a-z0-9])([A-Z])")
_CAMEL2 = re.compile(r"([A-Z]+)([A-Z][a-z])")
_WORDS = re.compile(r"[A-Za-z]+|\d+")
_SPLIT_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def _stem(w: str) -> str:
    if w.isdigit():
        return w
    if len(w) > 4 and w.endswith("ies"):
        w = w[:-3] + "y"
    elif len(w) > 4 and w.endswith("es") and w[:-2].endswith(("s", "x", "z", "ch", "sh")):
        w = w[:-2]
    elif len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")):
        w = w[:-1]
    if len(w) > 4 and w.endswith("ing"):
        w = w[:-3]
        if len(w) > 2 and w[-1] == w[-2] and w[-1] not in "lsz":
            w = w[:-1]
    elif len(w) > 3 and w.endswith("ed"):
        w = w[:-2]
        if len(w) > 2 and w[-1] == w[-2] and w[-1] not in "lsz":
            w = w[:-1]
    if len(w) > 2 and w.endswith("e"):
        w = w[:-1]
    return w


@lru_cache(maxsize=65536)
def _stem_full(w: str) -> str:
    """``_stem`` plus a derivational step so expiration/expires/expire and
    decoder/decode/decoding meet on one stem."""
    if w.isdigit():
        return w
    if len(w) > 7 and w.endswith("ation"):
        return _stem(w[:-5] + "e")
    if len(w) > 5 and w.endswith(("er", "or")) and not w.endswith(("header", "folder", "order", "border")):
        w = w[:-2] + "e"
    return _stem(w)


@lru_cache(maxsize=65536)
def _proc_word(m: str, stem: bool, keep_stopwords: bool) -> str:
    w = m.lower()
    if not keep_stopwords and (w in STOPWORDS or (len(w) < 2 and not w.isdigit())):
        return ""
    return _stem_full(w) if stem else w


def tokenize(text: str, stem: bool = True, keep_stopwords: bool = False) -> list[str]:
    """Split camelCase/PascalCase/snake_case/kebab-case/digits, lowercase, drop
    stopwords and single letters, apply light suffix stemming."""
    if not text:
        return []
    proc = _proc_word
    out = [x for x in [proc(m, stem, keep_stopwords) for m in _SPLIT_WORDS.findall(text)] if x]
    return out


# ==================================================================== BM25
class BM25:
    def __init__(self, docs: dict[str, Counter], k1: float = 1.2, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.keys = sorted(docs)
        self.len = {k: sum(docs[k].values()) for k in self.keys}
        n = len(self.keys)
        self.avg = (sum(self.len.values()) / n) if n else 0.0
        self.post: dict[str, dict[str, float]] = {}
        for k in self.keys:
            for term, tf in docs[k].items():
                self.post.setdefault(term, {})[k] = tf
        self.n = n
        self._idf: dict[str, float] = {}
        self._norm = {k: 1.0 - b + b * (self.len[k] / self.avg if self.avg else 1.0) for k in self.keys}

    def idf(self, term: str) -> float:
        v = self._idf.get(term)
        if v is None:
            df = len(self.post.get(term, ()))
            v = self._idf[term] = math.log(1.0 + (self.n - df + 0.5) / (df + 0.5))
        return v

    def score(self, terms: Union[Iterable[str], dict[str, float]]) -> tuple[dict[str, float], dict[str, list[str]]]:
        """Return (scores, matched terms per doc). ``terms`` may be a mapping
        ``{term: weight}`` (query expansion) or any iterable of terms (weight 1)."""
        scores: dict[str, float] = {}
        matched: dict[str, list[str]] = {}
        wmap = terms if isinstance(terms, dict) else {t: 1.0 for t in terms}
        for term in sorted(wmap):
            plist = self.post.get(term)
            if not plist:
                continue
            idf = self.idf(term) * wmap[term]
            for k, tf in plist.items():
                norm = self._norm[k]
                s = idf * tf * (self.k1 + 1.0) / (tf + self.k1 * norm)
                scores[k] = scores.get(k, 0.0) + s
                matched.setdefault(k, []).append(term)
        return scores, matched


NAME_WEIGHT = 3
PATH_WEIGHT = 2
BODY_CHARS = 4000
FILE_SUMMARY_CHARS = 1500


def _sym_body(index: RepoIndex, s: Symbol) -> str:
    fi = index.files.get(s.path)
    if fi is None:
        return ""
    try:
        lines = fi.file.lines()
    except Exception:
        return ""
    return "\n".join(lines[s.start_line - 1:s.end_line])[:BODY_CHARS]


def _file_text(sf: SourceFile) -> str:
    try:
        return sf.read_text()
    except Exception:
        return ""


def _path_terms(p: str) -> list[str]:
    out: list[str] = []
    for part in re.split(r"[/\\]", p):
        out.extend(tokenize(part.rsplit(".", 1)[0] if "." in part else part))
    return out


NAME_COVERAGE_BOOST = 1.0


def _name_boost(scores: dict[str, float], qterms: list[str], sym: dict[str, Symbol]) -> dict[str, float]:
    """Symbols whose *name* contains many distinct query terms are almost always
    the intended target; long bodies dilute BM25, so add a coverage multiplier."""
    uq = set(qterms)
    if not uq:
        return scores
    out = dict(scores)
    for k, v in scores.items():
        s = sym.get(k)
        if s is None:
            continue
        hit = len(uq & set(tokenize(s.name)))
        if hit:
            out[k] = v * (1.0 + NAME_COVERAGE_BOOST * hit / len(uq))
    return out


def build_bm25_parts(index: RepoIndex, k1: float = 1.2, b: float = 0.75):
    """Tokenise every symbol/file once; return ``(BM25, parts)`` where ``parts[key]``
    = ``(name_terms, head_terms, body_terms)`` is what the embedder consumes."""
    docs: dict[str, Counter] = {}
    parts: dict[str, tuple] = {}
    for s in index.iter_symbols():
        c: Counter = Counter()
        pt = _path_terms(s.path)
        for t in pt:
            c[t] += 1
        nm = tokenize(s.name)
        for t in nm:
            c[t] += NAME_WEIGHT
        sg = tokenize(s.signature)
        for t in sg:
            c[t] += 1
        dc = tokenize(s.docstring or "")
        for t in dc:
            c[t] += 1
        bd = tokenize(_sym_body(index, s))
        for t in bd:
            c[t] += 1
        docs[s.id] = c
        parts[s.id] = (nm, sg + dc, bd)
    for p in sorted(index.files):
        fi = index.files[p]
        c = Counter()
        pt = _path_terms(p)
        for t in pt:
            c[t] += PATH_WEIGHT
        summary = " ".join(s.name for s in fi.symbols) + " " + _file_text(fi.file)[:FILE_SUMMARY_CHARS]
        st = tokenize(summary)
        for t in st:
            c[t] += 1
        docs[p] = c
        parts[p] = (pt, [], st)
    return BM25(docs, k1, b), parts


def build_bm25(index: RepoIndex, k1: float = 1.2, b: float = 0.75) -> BM25:
    return build_bm25_parts(index, k1, b)[0]


_BM_MEMO: dict[tuple, tuple] = {}
_BM_LOCK = threading.Lock()


def _index_sig(index: RepoIndex) -> str:
    import hashlib
    h = hashlib.sha1()
    for p in sorted(index.files):
        fi = index.files[p]
        h.update(f"{p}\0{fi.file.sha1}\0{fi.file.size}\0".encode("utf-8", "replace"))
        for s in fi.symbols:
            h.update(f"{s.id}\0{s.start_line}\0{s.end_line}\0{s.signature}\0{(s.docstring or '')[:80]}\0".encode("utf-8", "replace"))
    return h.hexdigest()


def _bm25_cached(index: RepoIndex, k1: float, b: float):
    """``build_bm25_parts`` memoised on the (path, sha1) set (a rebuilt index with
    identical content reuses the tokenisation)."""
    key = (_index_sig(index), k1, b)
    hit = _BM_MEMO.get(key)
    if hit is None:
        hit = build_bm25_parts(index, k1, b)
        with _BM_LOCK:
            while len(_BM_MEMO) >= 3:
                _BM_MEMO.pop(next(iter(_BM_MEMO)), None)
            _BM_MEMO[key] = hit
    return hit


# ================================================================ PageRank
@dataclass
class PageRankResult:
    scores: dict[str, float]
    iterations: int
    converged: bool


def pagerank(adj: dict[str, dict[str, float]], personalization: Optional[dict[str, float]] = None,
             damping: float = 0.85, tol: float = 1e-9, max_iter: int = 100) -> PageRankResult:
    """Power iteration. Dangling nodes redistribute their mass via the
    personalisation vector (uniform when None). Scores sum to 1."""
    nodes = sorted(adj)
    n = len(nodes)
    if n == 0:
        return PageRankResult({}, 0, True)
    idx = {k: i for i, k in enumerate(nodes)}
    if personalization:
        tot = sum(v for k, v in personalization.items() if k in idx and v > 0)
    else:
        tot = 0.0
    if tot > 0:
        pers = [0.0] * n
        for k, v in personalization.items():  # type: ignore[union-attr]
            if k in idx and v > 0:
                pers[idx[k]] = v / tot
    else:
        pers = [1.0 / n] * n
    out_edges: list[list[tuple[int, float]]] = []
    for k in nodes:
        d = adj[k]
        s = sum(d.values())
        out_edges.append([(idx[t], w / s) for t, w in sorted(d.items()) if t in idx] if s > 0 else [])
    dangling = [i for i, e in enumerate(out_edges) if not e]
    x = list(pers)
    it, converged = 0, False
    for it in range(1, max_iter + 1):
        dmass = sum(x[i] for i in dangling)
        base = 1.0 - damping
        nx = [base * p + damping * dmass * p for p in pers]
        for i, edges in enumerate(out_edges):
            xi = x[i] * damping
            if xi:
                for j, w in edges:
                    nx[j] += xi * w
        s = sum(nx)
        if s > 0:
            nx = [v / s for v in nx]
        err = sum(abs(a - b) for a, b in zip(nx, x))
        x = nx
        if err < tol:
            converged = True
            break
    return PageRankResult({k: x[i] for k, i in idx.items()}, it, converged)


# ==================================================================== diff
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


def parse_unified_diff(text: str) -> dict[str, list[tuple[int, int]]]:
    """Parse unified diff text into {path: [(start, end)]} of *new-side* line ranges
    (1-based, inclusive). Pure deletions yield a one-line range at the deletion point.
    Deleted files are skipped."""
    res: dict[str, list[tuple[int, int]]] = {}
    cur: Optional[str] = None
    for line in re.split(r"\r\n|\r|\n", text or ""):
        if line.startswith("+++ "):
            p = line[4:].split("\t")[0].strip()
            if p == "/dev/null":
                cur = None
                continue
            if p.startswith('"') and p.endswith('"'):
                p = p[1:-1]
            if p.startswith("b/"):
                p = p[2:]
            cur = p
            res.setdefault(cur, [])
        elif line.startswith("--- "):
            continue
        elif line.startswith("diff --git"):
            cur = None
        elif cur is not None:
            m = _HUNK.match(line)
            if m:
                start = int(m.group(1))
                cnt = 1 if m.group(2) is None else int(m.group(2))
                if cnt == 0:
                    res[cur].append((max(start, 1), max(start, 1)))
                else:
                    res[cur].append((start, start + cnt - 1))
    return res


class GitError(RuntimeError):
    pass


def git_diff(root: str, rev: Optional[str] = None) -> str:
    """Run ``git diff -U0`` in ``root`` (working tree vs ``rev``, default HEAD)."""
    def run(args: list[str]) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(["git", "-C", root, "-c", "core.quotepath=false", *args], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=60)
        except FileNotFoundError as e:
            raise GitError("git not found: git must be installed and on PATH") from e
        except subprocess.TimeoutExpired as e:
            raise GitError("git diff timed out") from e

    if rev is not None and (rev.startswith("-") or "\x00" in rev or "\n" in rev):
        # a revision beginning with "-" would be parsed as a git option (e.g. --output=FILE)
        raise GitError(f"invalid git revision: {rev!r}")
    chk = run(["rev-parse", "--is-inside-work-tree"])
    if chk.returncode != 0:
        raise GitError(f"'{root}' is not a git repository: {chk.stderr.strip()}")
    r = run(["diff", "--unified=0", "--no-color", "--no-ext-diff", "--no-textconv", rev or "HEAD", "--"])
    if r.returncode != 0 and rev is None:
        r = run(["diff", "--unified=0", "--no-color", "--no-ext-diff", "--no-textconv", "--"])  # no commits yet
    if r.returncode != 0:
        raise GitError(f"git diff failed: {r.stderr.strip()}")
    return r.stdout


# ================================================================== ranking
@dataclass
class RankConfig:
    alpha: float = 0.50   # personalised PageRank
    beta: float = 0.35    # BM25
    gamma: float = 0.15   # structural importance
    delta: float = 0.40   # semantic similarity (OZ-010)
    damping: float = 0.85
    tol: float = 1e-9
    max_iter: int = 100
    k1: float = 1.2
    b: float = 0.75
    reverse_factor: float = 0.5   # share of relevance that flows backwards (to callers)
    bm25_seed_top: int = 30
    query_mass: float = 1.0
    files_mass: float = 1.0
    diff_mass: float = 2.0
    diff_symbol_bonus: float = 0.35   # direct bonus for symbols covering changed lines
    diff_file_bonus: float = 0.10
    files_bonus: float = 0.15
    limit: Optional[int] = None
    graph_weights: GraphWeights = field(default_factory=GraphWeights)
    # Monorepo (OZ-017). All inert unless ``package_map`` (a packages.PackageMap)
    # is supplied with >= 2 packages, so single-package repos rank unchanged.
    package: Optional[str] = None            # keep only this package + its direct deps
    same_package_boost: float = 1.25         # multiplier for nodes in the seeds' package(s)
    package_map: Optional[object] = None
    # Semantic search (OZ-010). "auto" = built-in offline embedding (+ lexicon query
    # expansion); "off" = lexical only (pre-0.2 behaviour); "builtin"; "external"
    # (``embedder`` or fastembed/sentence-transformers, else falls back to builtin).
    semantic: str = "auto"
    synonym_weight: float = 0.5          # weight of lexicon-expanded query terms
    synonym_max_df: float = 0.04         # only expand query words found in <= this share of symbols
    synonym_gain: float = 0.15           # weight of the (normalised) synonym-BM25 channel
    synonym_cap: float = 0.5             # synonym BM25 gain <= this x best direct BM25 score
    embedder: Optional[object] = None    # an embed.Embedder (tests / custom models)
    embed_model: Optional[str] = None    # external model name
    embed_persist: Optional[bool] = None # None: only if <root>/.ctxforge exists
    sem_seed_top: int = 10
    sem_seed_mass: float = 0.5
    sem_confidence: float = 0.35         # best cosine at which semantic signal counts fully
    sem_min_nodes: int = 150             # built-in model: signal fades in up to this repo size
    sem_min: float = 0.2                 # cosines below are ignored
    # PageRank fusion: "legacy" = raw normalised PPR; "spread" = PPR minus its own
    # restart mass (seeds already earn their BM25/semantic score directly, so only
    # what *flowed in* from neighbours is added).
    ppr_mode: str = "legacy"
    # With a query and nothing else (no --files/diff) the directly matching symbols
    # must outrank the neighbours PageRank spreads mass to: alpha and gamma are
    # divided by this factor (1.0 = old behaviour).
    query_focus: float = 20.0
    # Adaptive fusion: when one candidate already matches most of the query's
    # (idf-weighted) terms directly, the query is "lexical" and the semantic /
    # synonym channels are damped so they cannot crowd out the exact matches.
    # confidence = smoothstep((coverage - adaptive_lo) / (adaptive_hi - adaptive_lo)).
    adaptive: bool = True
    adaptive_lo: float = 0.6
    adaptive_hi: float = 0.75
    adaptive_name_lo: float = 0.35       # name coverage that alone marks a direct hit
    adaptive_name_hi: float = 0.5
    adaptive_sem_damp: float = 1.0       # delta *= 1 - damp * confidence
    adaptive_syn_damp: float = 1.0       # synonym gain/cap *= 1 - damp * confidence_syn
    adaptive_seed_damp: float = 1.0      # sem_seed_mass *= 1 - damp * confidence_syn
    adaptive_syn_lo: float = 0.6        # synonym / semantic-seed channels use their own thresholds
    adaptive_syn_hi: float = 0.75


@dataclass
class RankedItem:
    key: str                 # file path or symbol id
    score: float
    reasons: list[str] = field(default_factory=list)

    @property
    def is_symbol(self) -> bool:
        return "::" in self.key


def _clean_rel(f: str) -> str:
    f = f.replace("\\", "/")
    while f.startswith("./"):
        f = f[2:]
    return f


def _norm(d: dict[str, float]) -> dict[str, float]:
    m = max(d.values(), default=0.0)
    return {k: v / m for k, v in d.items()} if m > 0 else {k: 0.0 for k in d}


def _label(key: str, sym: dict[str, Symbol]) -> str:
    if key in sym:
        s = sym[key]
        stem = s.path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        return f"{stem}.{s.qualname}"
    return key


def _overlaps(s: Symbol, ranges: list[tuple[int, int]]) -> bool:
    return any(a <= s.end_line and b >= s.start_line for a, b in ranges)


def _smooth(cov: float, lo: float, hi: float) -> float:
    if hi <= lo:
        return 0.0
    x = min(1.0, max(0.0, (cov - lo) / (hi - lo)))
    return x * x * (3.0 - 2.0 * x)


def _direct_coverage(bm25, qterms: list[str], bm_scores: dict[str, float],
                     bm_matched: dict[str, list[str]], sym: dict) -> tuple[float, float]:
    """``(coverage, name_coverage)``: share of the query's idf-weighted terms matched
    by the single best of the top-5 direct BM25 hits anywhere / by its *name*
    (1.0 = one candidate matches every query term)."""
    if bm25 is None or not bm_scores:
        return 0.0, 0.0
    uq = set(qterms)
    tot = sum(bm25.idf(t) for t in uq if t in bm25.post)
    if tot <= 0:
        return 0.0, 0.0
    top = sorted(bm_scores, key=lambda k: (-bm_scores[k], k))[:5]
    cov = max(sum(bm25.idf(t) for t in set(bm_matched.get(k, ()))) for k in top) / tot
    ncov = max((sum(bm25.idf(t) for t in uq & set(tokenize(sym[k].name)) if t in bm25.post) / tot
                for k in top if k in sym), default=0.0)
    return cov, ncov


def rank(index: RepoIndex, query: Optional[str] = None, files: Optional[Iterable[str]] = None,
         diff: Union[str, dict, None] = None, config: RankConfig = RankConfig(),
         graph: Optional[RepoGraph] = None) -> list[RankedItem]:
    cfg = config
    g = graph or build_graph(index, cfg.graph_weights)
    nodes = g.nodes
    if not nodes:
        return []
    sym = index.symbol_by_id()

    # structural importance (global PageRank + in-degree)
    glob = pagerank(g.out, None, cfg.damping, cfg.tol, cfg.max_iter).scores
    indeg = {n: float(g.in_degree(n)) for n in nodes}
    struct_pr, struct_in = _norm(glob), _norm(indeg)
    structural = {n: 0.7 * struct_pr[n] + 0.3 * struct_in[n] for n in nodes}

    # --- seeds
    qterms: list[str] = []
    qdisplay: dict[str, str] = {}
    bm_scores: dict[str, float] = {}
    bm_matched: dict[str, list[str]] = {}
    mode = _sem_mode(cfg)
    exp: dict[str, tuple[float, str]] = {}
    qw: dict[str, float] = {}
    parts: dict[str, tuple] = {}
    sem_raw: dict[str, float] = {}
    sem_model = None
    syn_scores: dict[str, float] = {}
    syn_matched: dict[str, list[str]] = {}
    if query and query.strip():
        raws = _WORDS.findall(_CAMEL2.sub(r"\1 \2", _CAMEL1.sub(r"\1 \2", query)))
        for raw in raws:
            for t in tokenize(raw):
                qterms.append(t)
                qdisplay.setdefault(t, raw.lower())
        if qterms:
            bm25, parts = _bm25_cached(index, cfg.k1, cfg.b)
            qw = {t: 1.0 for t in qterms}
            if mode != "off" and cfg.synonym_weight > 0:
                exp = _lexicon.expand([r.lower() for r in raws], cfg.synonym_weight,
                                       keep=lambda st: bm25.n == 0 or len(bm25.post.get(st, ())) <= cfg.synonym_max_df * bm25.n)
                for t, (w, _o) in exp.items():
                    qw.setdefault(t, w)
            bm_scores, bm_matched = bm25.score({t: 1.0 for t in qterms})
            bm_scores = _name_boost(bm_scores, qterms, sym)
            extra = {t: w for t, w in qw.items() if t not in set(qterms)}
            if extra:
                es, em = bm25.score(extra)
                syn_scores = es
                for k in em:
                    syn_matched[k] = em[k]
            if mode != "off":
                sem_raw, sem_model = _semantic_scores(index, cfg, query, qw, parts, mode, nodes)
    bm_norm = _norm(bm_scores)
    syn_norm = _norm(syn_scores)
    cov, ncov = _direct_coverage(bm25 if qterms else None, qterms, bm_scores, bm_matched, sym) if (cfg.adaptive and not files and not diff) else (0.0, 0.0)   # file/diff context: the query is secondary, keep fusion as is
    name_conf = _smooth(ncov, cfg.adaptive_name_lo, cfg.adaptive_name_hi)
    direct_conf = max(_smooth(cov, cfg.adaptive_lo, cfg.adaptive_hi), name_conf)
    syn_conf = max(_smooth(cov, cfg.adaptive_syn_lo, cfg.adaptive_syn_hi), name_conf)
    delta_eff = cfg.delta * (1.0 - cfg.adaptive_sem_damp * direct_conf)
    syn_gain_eff = cfg.synonym_gain * (1.0 - cfg.adaptive_syn_damp * syn_conf)
    seed_mass_eff = cfg.sem_seed_mass * (1.0 - cfg.adaptive_seed_damp * syn_conf)
    # seed scores: direct BM25 plus synonym gain bounded by ``synonym_cap`` x best direct score
    seed_scores = dict(bm_scores)
    if syn_scores:
        cap = cfg.synonym_cap * (1.0 - cfg.adaptive_syn_damp * syn_conf) * max(bm_scores.values(), default=0.0)
        for k, v in syn_scores.items():
            seed_scores[k] = seed_scores.get(k, 0.0) + (min(v, cap) if cap > 0 else v)
    sem_n, sem_top = _sem_normalise(sem_raw, nodes, cfg, isinstance(sem_model, tuple))

    seeds: dict[str, float] = {}
    seed_why: dict[str, str] = {}
    bonus: dict[str, float] = {}

    if seed_scores:
        top = sorted(seed_scores.items(), key=lambda kv: (-kv[1], kv[0]))[:cfg.bm25_seed_top]
        tot = sum(v for _, v in top)
        for k, v in top:
            seeds[k] = seeds.get(k, 0.0) + cfg.query_mass * v / tot
    if sem_top:
        tot = sum(sem_raw[k] for k in sem_top)
        for k in sem_top:
            seeds[k] = seeds.get(k, 0.0) + seed_mass_eff * sem_raw[k] / tot
    file_set = [_clean_rel(f) for f in (files or [])]
    file_set = sorted({f for f in file_set if f in index.files})
    for f in file_set:
        seeds[f] = seeds.get(f, 0.0) + cfg.files_mass / len(file_set)
        bonus[f] = bonus.get(f, 0.0) + cfg.files_bonus
        seed_why[f] = "file: given via --files"

    diff_ranges: dict[str, list[tuple[int, int]]] = {}
    if diff:
        diff_ranges = parse_unified_diff(diff) if isinstance(diff, str) else {k: list(v) for k, v in diff.items()}
        diff_ranges = {p: r for p, r in diff_ranges.items() if p in index.files and r}
    diff_syms: dict[str, tuple[float, str]] = {}
    for p in sorted(diff_ranges):
        rngs = diff_ranges[p]
        rtxt = ", ".join(f"{a}-{b}" if a != b else str(a) for a, b in sorted(rngs))
        hit = [s for s in index.files[p].symbols if _overlaps(s, rngs)]
        # ancestors of other hits are weaker seeds (innermost symbol is the strong one)
        anc = set()
        for s in hit:
            q = s.parent
            while q and q in sym:
                anc.add(q)
                q = sym[q].parent
        for s in hit:
            strong = s.id not in anc
            diff_syms[s.id] = (1.0 if strong else 0.25, f"diff: lines {rtxt} changed ({p})")
    if diff_ranges:
        weights: dict[str, float] = {}
        for p in diff_ranges:
            weights[p] = 1.0
        for sid, (w, _) in diff_syms.items():
            weights[sid] = 3.0 * w
        tot = sum(weights.values())
        for k, v in weights.items():
            seeds[k] = seeds.get(k, 0.0) + cfg.diff_mass * v / tot
        for p, r in diff_ranges.items():
            rtxt = ", ".join(f"{a}-{b}" if a != b else str(a) for a, b in sorted(r))
            seed_why[p] = f"diff: lines {rtxt} changed"
            bonus[p] = bonus.get(p, 0.0) + cfg.diff_file_bonus
        for sid, (w, why) in diff_syms.items():
            seed_why[sid] = why.rsplit(" (", 1)[0]
            bonus[sid] = bonus.get(sid, 0.0) + cfg.diff_symbol_bonus * w

    seeded = bool(seeds)
    contrib_adj = g.transition(cfg.reverse_factor)
    rev_adj: dict[str, list[tuple[str, float]]] = {}
    if seeded:
        for u in sorted(contrib_adj):
            for t, w in sorted(contrib_adj[u].items()):
                rev_adj.setdefault(t, []).append((u, w))
    if seeded:
        ppr_res = pagerank(contrib_adj, seeds, cfg.damping, cfg.tol, cfg.max_iter)
        ppr = ppr_res.scores
        if cfg.ppr_mode == "spread":
            tot_s = sum(seeds.values())
            restart = (1.0 - cfg.damping)
            ppr_eff = {k: max(0.0, v - restart * seeds.get(k, 0.0) / tot_s) for k, v in ppr.items()}
        else:
            ppr_eff = ppr
        ppr_n = _norm(ppr_eff)
        focus = cfg.query_focus if ((seed_scores or sem_n) and not file_set and not diff_ranges) else 1.0
        focus = max(focus, 1e-9)
        final = {n: cfg.alpha / focus * ppr_n.get(n, 0.0) + cfg.beta * bm_norm.get(n, 0.0)
                 + delta_eff * sem_n.get(n, 0.0) + syn_gain_eff * syn_norm.get(n, 0.0)
                 + cfg.gamma / focus * structural[n] + bonus.get(n, 0.0) for n in nodes}
    else:
        ppr, ppr_n = {}, {}
        final = dict(structural)

    # --- monorepo: same-package boost / package filter (OZ-017)
    pmap = cfg.package_map
    pkg_of: dict[str, str] = {}
    boosted_pkgs: set[str] = set()
    allowed: Optional[set[str]] = None
    if pmap is not None and len(getattr(pmap, "packages", ())) > 1:
        def _pk(key: str) -> Optional[str]:
            if key not in pkg_of:
                pk = pmap.package_of(key)
                pkg_of[key] = pk.name if pk else ""
            return pkg_of[key] or None
        if cfg.package:
            target = pmap.resolve_name(cfg.package)
            allowed = set()
            if target is not None:
                allowed = {target.name, *target.deps}
        if seeded and cfg.same_package_boost and cfg.same_package_boost != 1.0:
            boosted_pkgs = {pk for pk in (_pk(k) for k in seeds) if pk}
            if boosted_pkgs:
                for n in nodes:
                    if _pk(n) in boosted_pkgs:
                        final[n] *= cfg.same_package_boost
        if allowed is not None:
            nodes_ok = [n for n in nodes if _pk(n) in allowed]
        else:
            nodes_ok = None
    else:
        nodes_ok = None

    # --- reasons
    seed_keys = set(seeds)
    items: list[RankedItem] = []
    order = sorted(nodes if nodes_ok is None else nodes_ok, key=lambda n: (-final[n], n))
    if cfg.limit:
        order = order[:cfg.limit]
    for pos, n in enumerate(order):
        if final[n] <= 0:
            continue
        rs: list[str] = []
        if n in bm_matched:
            ms = set(bm_matched[n])
            seen: list[str] = []
            for t in qterms:
                if t in ms and t not in seen:
                    seen.append(t)
            words = " ".join(qdisplay.get(t, t) for t in seen)
            rs.append(f"BM25 match: '{words}' ({bm_scores[n]:.2f})")
        if pos < 80 and n in sem_n and sem_raw.get(n, 0.0) >= max(cfg.sem_min, 0.3) and sem_n[n] >= 0.35:
            rs.append(_semantic_reason(n, sem_raw[n], sem_model, qw, exp, qdisplay, parts, sym))
        if n in syn_matched and syn_norm.get(n, 0.0) >= 0.3 and not any(r.startswith("semantic match") for r in rs):
            t = max(syn_matched[n], key=lambda x: (qw.get(x, 0.0), x))
            rs.append(f"synonym match: {_surface(t, n, sym)} ~ '{exp[t][1] if t in exp else t}'")
        if n in seed_why:
            rs.append(seed_why[n])
        if seeded:
            # call-graph relations to seeds
            rel = 0
            for c, _, _ in g.callers(n):
                if c in seed_keys and c != n and rel < 2:
                    rs.append(f"caller: {_label(c, sym)} -> this")
                    rel += 1
            for t, _, ks in g.successors(n):
                if t in seed_keys and "references" in ks and rel < 3:
                    rs.append(f"callee: this -> {_label(t, sym)}")
                    rel += 1
            if n not in seed_keys or not rs:
                best, bw = None, 0.0
                for u, w in rev_adj.get(n, ()):
                    tot_out = sum(contrib_adj[u].values())
                    c = ppr.get(u, 0.0) * w / tot_out if tot_out else 0.0
                    if c > bw:
                        best, bw = u, c
                if best is not None and ppr_n.get(n, 0.0) > 0.01:
                    rs.append(f"PageRank spread via {_label(best, sym) if best in sym else best}")
        if not rs:
            rs.append(f"structural importance: global PageRank {glob[n]:.4f}, in-degree {int(indeg[n])}")
        elif seeded and structural[n] > 0.5:
            rs.append(f"structural importance: in-degree {int(indeg[n])}")
        if boosted_pkgs and pkg_of.get(n) in boosted_pkgs:
            rs.append(f"same package: {pkg_of[n]}")
        items.append(RankedItem(n, final[n], rs))
    return items


# =============================================================== candidates
def _fallback_tokenizer():
    class _T:
        name, exact = "len3", False

        def count(self, text: str) -> int:
            return len(text) // 3 + 1
    return _T()


def _first_line(doc: Optional[str]) -> str:
    if not doc:
        return ""
    for ln in doc.strip().splitlines():
        if ln.strip():
            return ln.strip()
    return ""


def _lang_of(index: RepoIndex, path: str) -> str:
    fi = index.files.get(path)
    return (fi.file.language or "") if fi else ""


FULL_COVERAGE = 8          # FULL texts are built for ~FULL_COVERAGE x budget tokens of top items
_FULL_CACHE: dict[tuple, int] = {}
_FULL_CACHE_MAX = 50000


def _full_cost(count, tok_id: str, key: tuple, text: str) -> int:
    k = (tok_id,) + key
    v = _FULL_CACHE.get(k)
    if v is None:
        if len(_FULL_CACHE) >= _FULL_CACHE_MAX:
            _FULL_CACHE.clear()
        v = _FULL_CACHE[k] = count(text)
    return v


def to_candidates(index: RepoIndex, ranked: list[RankedItem], tokenizer=None,
                  budget: Optional[int] = None) -> list[Candidate]:
    """Convert ranked items into packer candidates with FULL/SIGNATURE/NAME texts.

    With ``budget`` set, only the best-ranked items that together cover about
    ``FULL_COVERAGE * budget`` tokens (cheap char-based estimate) get a FULL
    resolution; the tail is offered as signature/name only. That avoids
    tokenising the bodies of items that can never be packed in full."""
    if tokenizer is None:
        try:
            from .tokens import get_tokenizer  # type: ignore
            tokenizer = get_tokenizer("auto")
        except Exception:
            tokenizer = _fallback_tokenizer()
    count = tokenizer.count
    sym = index.symbol_by_id()
    children_of: dict[str, list[str]] = {}
    for s in index.iter_symbols():
        children_of.setdefault(s.parent if s.parent in sym else s.path, []).append(s.id)

    tok_id = f"{getattr(tokenizer, 'name', '')}:{id(tokenizer)}"
    allow = (budget * FULL_COVERAGE * 3) if (budget and budget > 0) else None   # in chars (~3 chars/token)
    spent = 0
    out: list[Candidate] = []
    for it in ranked:
        key = it.key
        want_full = allow is None or spent < allow
        if key in sym:
            s = sym[key]
            full = _sym_full(index, s) if want_full else ""
            spent += len(full)
            sig = s.signature.rstrip()
            doc1 = _first_line(s.docstring)
            if doc1:
                sig += ('\n    """' + doc1 + '"""') if _lang_of(index, s.path) == "python" else "\n    // " + doc1
            name = f"{s.kind} {s.name}  # {s.path}:{s.start_line}"
            texts = {Resolution.SIGNATURE: sig, Resolution.NAME: name}
            costs = {r: count(t) for r, t in texts.items()}
            if want_full:
                fi_ = index.files.get(s.path)
                texts[Resolution.FULL] = full
                costs[Resolution.FULL] = _full_cost(
                    count, tok_id, (s.path, fi_.file.sha1 if fi_ else "", s.start_line, s.end_line), full)
            cand = Candidate(key=key, path=s.path, symbol_id=s.id, score=it.score, reasons=list(it.reasons),
                             costs=costs, texts=texts,
                             parent_key=(s.parent if s.parent in sym else s.path),
                             children=list(children_of.get(s.id, [])))
        elif key in index.files:
            fi = index.files[key]
            text = _file_text(fi.file) if want_full else ""
            spent += len(text)
            header = [f"# {key}"]
            header += [f"import -> {i.resolved_path or i.target}" for i in fi.imports][:20]
            tops = [s for s in fi.symbols if not (s.parent in sym)]
            if tops:
                header.append("defines: " + ", ".join(f"{s.kind} {s.name}" for s in tops[:30]))
            texts = {Resolution.SIGNATURE: "\n".join(header), Resolution.NAME: key}
            if text:
                texts[Resolution.FULL] = text
            costs = {r: count(t) for r, t in texts.items() if r != Resolution.FULL}
            if text:
                costs[Resolution.FULL] = _full_cost(count, tok_id, (key, fi.file.sha1, 0, 0), text)
            cand = Candidate(key=key, path=key, symbol_id=None, score=it.score, reasons=list(it.reasons),
                             costs=costs, texts=texts,
                             parent_key=None, children=list(children_of.get(key, [])))
        else:
            continue
        out.append(cand)
    return out


def _sym_full(index: RepoIndex, s: Symbol) -> str:
    fi = index.files.get(s.path)
    if fi is None:
        return s.signature
    try:
        lines = fi.file.lines()
    except Exception:
        return s.signature
    return "\n".join(lines[s.start_line - 1:s.end_line])


# ================================================================ semantic (OZ-010)
def _sem_mode(cfg: RankConfig) -> str:
    m = (cfg.semantic or "auto").strip().lower()
    if m in ("off", "none", "false", "0", "no"):
        return "off"
    if m == "external":
        return "external"
    if m == "auto" and cfg.embedder is not None:
        return "external"
    return "builtin"      # "auto" / "builtin"


def _node_text(index: RepoIndex, key: str, sym: dict[str, Symbol]) -> str:
    s = sym.get(key)
    if s is not None:
        return _embed.external_doc_text(s.kind, s.name, s.signature, s.docstring or "", _sym_body(index, s), s.path)
    fi = index.files.get(key)
    if fi is None:
        return key
    names = ", ".join(x.name for x in fi.symbols[:40])
    return f"file {key}\n{names}\n{_file_text(fi.file)[:600]}"


def _semantic_scores(index: RepoIndex, cfg: RankConfig, query: str, qw: dict[str, float],
                     parts: dict[str, tuple], mode: str, nodes) -> tuple[dict[str, float], object]:
    """Cosine similarity per node. Returns (scores, model) where ``model`` is a
    BuiltinModel, or ``("external", name)``. Never raises: on any failure -> ({}, None)."""
    root = getattr(index, "root", None)
    shas = [(p, fi.file.sha1) for p, fi in index.files.items()]
    if mode == "external":
        try:
            emb = cfg.embedder or _embed.load_external_embedder(cfg.embed_model)
            if emb is not None:
                sym = index.symbol_by_id()
                texts = {k: _node_text(index, k, sym) for k in nodes}
                sc = _embed.external_scores(emb, query, texts, root, cfg.embed_persist)
                return sc, ("external", getattr(emb, "name", type(emb).__name__))
        except Exception:
            pass          # silently fall back to the built-in model
    try:
        model = _embed.load_or_fit(root, shas, lambda: parts, cfg.embed_persist)
        q = model.query_vector(qw)
        return model.scores(q), model
    except Exception:
        return {}, None


def _sem_normalise(sem_raw: dict[str, float], nodes, cfg: RankConfig, external: bool = False):
    if not sem_raw:
        return {}, []
    vals = {k: sem_raw[k] for k in nodes if sem_raw.get(k, 0.0) >= cfg.sem_min}
    if not vals:
        return {}, []
    mx = max(vals.values())
    conf = min(1.0, mx / cfg.sem_confidence) if cfg.sem_confidence > 0 else 1.0
    # a model fitted on a handful of symbols says little: fade the signal in with repo size
    if cfg.sem_min_nodes > 0 and not external:
        conf *= min(1.0, len(sem_raw) / cfg.sem_min_nodes)
    norm = {k: v / mx * conf for k, v in vals.items()}
    top = sorted(vals, key=lambda k: (-vals[k], k))[:max(0, cfg.sem_seed_top)]
    return norm, top


def _surface(stem: str, key: str, sym: dict[str, Symbol]) -> str:
    """A readable word for a stem, taken from the symbol's own name/path/signature."""
    s = sym.get(key)
    texts = [s.name, s.signature, s.docstring or ""] if s else [key]
    for tx in texts:
        for w in _SPLIT_WORDS.findall(tx):
            if _proc_word(w, True, True) == stem:
                return w.lower()
    return stem


def _semantic_reason(key: str, raw: float, model, qw: dict[str, float], exp: dict, qdisplay: dict,
                     parts: dict, sym: dict[str, Symbol]) -> str:
    head = f"semantic match ({raw:.2f})"
    if isinstance(model, tuple):
        return f"{head}: embedding similarity [{model[1]}]"
    if model is None or key not in parts:
        return head
    name, headt, _body = parts[key][0], parts[key][1], parts[key][2]
    cand = list(dict.fromkeys(list(name) + list(headt)))[:60]
    best, bs = None, 0.0
    for t, w in qw.items():
        origin = exp[t][1] if t in exp and t not in qdisplay else None
        for u in cand:
            if u == t and origin is None:
                continue                   # plain lexical hit, not a semantic one
            c = w * model.term_sim(t, u)
            if c > bs:
                best, bs = (u, t, origin), c
    if best is None or bs < 0.15:
        return head
    u, t, origin = best
    q = origin if origin else qdisplay.get(t, t)
    return f"{head}: {_surface(u, key, sym)} ~ '{q}'"
