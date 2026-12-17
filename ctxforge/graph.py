"""Directed weighted file/symbol graph built from a RepoIndex (OZ-003).

Nodes: file paths ("src/a.py") and symbol ids ("src/a.py::Foo.bar").
Edge kinds:
  contains    file   -> symbol it defines
  member      method -> enclosing class/symbol (``Symbol.parent``)
  references  symbol (or file for module-level uses) -> definition(s) of the referenced name
  imports     file   -> resolved imported file
  inherits    subclass -> base class; overriding method -> overridden base method (OZ-011)
Pure Python, no dependencies.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import log
from typing import Iterable, Optional

from .models import EXTERNAL, RepoIndex
from .parser import BUILTIN_METHOD_NAMES as _BUILTIN_METHODS

# Default edge weights (tunable through GraphWeights).
W_CONTAINS = 0.5
W_MEMBER = 1.0
W_IMPORTS = 0.8
W_REF_CALL = 1.0
W_REF_NAME = 0.4
W_REF_IMPORT = 0.6
MAX_REF_MULTIPLIER = 3.0  # repeated references saturate
W_INHERITS = 0.8          # subclass -> base class
W_OVERRIDE = 0.6          # overriding method -> overridden method
W_RESOLVED_BOOST = 1.5    # reference resolved to a definite symbol (OZ-011)
W_QUALIFIED_GUESS = 0.7   # qualified reference we could not resolve: name-match fallback, down-weighted

CONTAINS, MEMBER, REFERENCES, IMPORTS, INHERITS = "contains", "member", "references", "imports", "inherits"
STRUCTURAL_KINDS = frozenset({REFERENCES, IMPORTS})


@dataclass(frozen=True)
class GraphWeights:
    contains: float = W_CONTAINS
    member: float = W_MEMBER
    imports: float = W_IMPORTS
    ref_call: float = W_REF_CALL
    ref_name: float = W_REF_NAME
    ref_import: float = W_REF_IMPORT
    inherits: float = W_INHERITS
    override: float = W_OVERRIDE
    resolved_boost: float = W_RESOLVED_BOOST
    qualified_guess: float = W_QUALIFIED_GUESS


class RepoGraph:
    """Adjacency-dict graph with forward and reverse (callers) access."""

    def __init__(self) -> None:
        self.out: dict[str, dict[str, float]] = {}
        self.inn: dict[str, dict[str, float]] = {}
        self.kinds: dict[tuple[str, str], set[str]] = {}
        self.node_kind: dict[str, str] = {}  # "file" | "symbol"

    # ---------------------------------------------------------------- build
    def add_node(self, node: str, kind: str = "symbol") -> None:
        if node not in self.node_kind:
            self.node_kind[node] = kind
            self.out[node] = {}
            self.inn[node] = {}

    def add_edge(self, src: str, dst: str, weight: float, kind: str) -> None:
        if src == dst or weight <= 0:
            return
        self.add_node(src)
        self.add_node(dst)
        self.out[src][dst] = self.out[src].get(dst, 0.0) + weight
        self.inn[dst][src] = self.inn[dst].get(src, 0.0) + weight
        self.kinds.setdefault((src, dst), set()).add(kind)

    # --------------------------------------------------------------- access
    @property
    def nodes(self) -> list[str]:
        return sorted(self.node_kind)

    def __len__(self) -> int:
        return len(self.node_kind)

    def __contains__(self, n: str) -> bool:
        return n in self.node_kind

    def edge_count(self) -> int:
        return sum(len(d) for d in self.out.values())

    def successors(self, node: str) -> list[tuple[str, float, frozenset]]:
        return [(d, w, frozenset(self.kinds[(node, d)])) for d, w in sorted(self.out.get(node, {}).items())]

    def callers(self, node: str, kinds: Optional[Iterable[str]] = (REFERENCES,)) -> list[tuple[str, float, frozenset]]:
        """Reverse access: nodes pointing at ``node`` (default: via references)."""
        ks = None if kinds is None else set(kinds)
        res = []
        for s, w in sorted(self.inn.get(node, {}).items()):
            k = self.kinds[(s, node)]
            if ks is None or k & ks:
                res.append((s, w, frozenset(k)))
        return res

    def in_degree(self, node: str, kinds: Optional[Iterable[str]] = STRUCTURAL_KINDS) -> int:
        return len(self.callers(node, kinds))

    def out_degree(self, node: str) -> int:
        return len(self.out.get(node, {}))

    def transition(self, reverse_factor: float = 0.0) -> dict[str, dict[str, float]]:
        """Weighted adjacency used for random walks: forward edges plus
        ``reverse_factor`` x the reversed edges (so relevance also flows to callers)."""
        if reverse_factor <= 0:
            return self.out
        adj: dict[str, dict[str, float]] = {n: dict(d) for n, d in self.out.items()}
        for s, d in self.out.items():
            for t, w in d.items():
                adj[t][s] = adj[t].get(s, 0.0) + w * reverse_factor
        return adj


def build_graph(index: RepoIndex, weights: GraphWeights = GraphWeights()) -> RepoGraph:
    if not getattr(index, "refs_resolved", False):
        from .parser import resolve_references
        resolve_references(index)       # derived data; idempotent
    g = RepoGraph()
    files = sorted(index.files)
    for p in files:
        g.add_node(p, "file")
    by_name = index.symbols_by_name()
    sym_by_id = index.symbol_by_id()
    for sid in sym_by_id:
        g.add_node(sid, "symbol")

    for p in files:
        fi = index.files[p]
        for s in fi.symbols:
            g.add_edge(p, s.id, weights.contains, CONTAINS)
            if s.parent and s.parent in sym_by_id:
                g.add_edge(s.id, s.parent, weights.member, MEMBER)
        for imp in fi.imports:
            if imp.resolved_path and imp.resolved_path in index.files:
                g.add_edge(p, imp.resolved_path, weights.imports, IMPORTS)

    imported: dict[str, set[str]] = {
        p: {i.resolved_path for i in index.files[p].imports if i.resolved_path} for p in files
    }
    kind_w = {"call": weights.ref_call, "name": weights.ref_name, "import": weights.ref_import}
    for p in files:
        fi = index.files[p]
        agg: dict[tuple[str, str], list] = {}  # (src,dst) -> [weight_sum, count, maxbase]
        for r in fi.references:
            res = getattr(r, "resolved", None)
            if res == EXTERNAL:
                continue                    # provably outside the repo: no name-match guess
            if getattr(r, "qonly", False) and not res:
                continue
            src = r.src_symbol if r.src_symbol in sym_by_id else p
            base = kind_w.get(r.kind, weights.ref_name)
            if res and res in sym_by_id:
                if res == src:
                    continue
                chosen = [sym_by_id[res]]
                base *= weights.resolved_boost
            else:
                defs = by_name.get(r.name)
                if not defs:
                    continue
                targets = [d for d in defs if d.id != src]
                if not targets:
                    continue
                same = [d for d in targets if d.path == p]
                near = same or [d for d in targets if d.path in imported[p]]
                chosen = near or targets
                if getattr(r, "qualifier", None):
                    base *= weights.qualified_guess
                    if r.name in _BUILTIN_METHODS:
                        base *= 0.5         # ``x.append()`` & co. almost never mean a repo symbol
            share = base / len(chosen)
            for d in chosen:
                a = agg.setdefault((src, d.id), [0.0, 0, 0.0])
                a[0] += share
                a[1] += 1
                a[2] = max(a[2], share)
        for (src, dst), (_, cnt, mx) in sorted(agg.items()):
            mult = min(1.0 + 0.5 * log(cnt), MAX_REF_MULTIPLIER)
            g.add_edge(src, dst, mx * mult, REFERENCES)
    for sub, base_id in getattr(index, "inherit_edges", ()):
        if sub in sym_by_id and base_id in sym_by_id:
            is_cls = sym_by_id[sub].kind in ("class", "struct", "interface", "enum")
            g.add_edge(sub, base_id, weights.inherits if is_cls else weights.override, INHERITS)
    return g
