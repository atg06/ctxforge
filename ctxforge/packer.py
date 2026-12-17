"""Token-budget packer (OZ-004).

Multiple-choice knapsack: every candidate may be packed at one of its available
resolutions (NAME < SIGNATURE < FULL) or omitted; value of an option is
``score * weight[resolution]`` and its cost is ``costs[res] + overhead_per_item``.

Algorithm
  1. Per item, build the upper convex hull of (cost, value) options starting at
     the origin ("omitted"). All hull steps of all items are applied in order of
     decreasing incremental efficiency dv/dc (the classic LP-relaxation greedy of
     MCKP); a step that does not fit is skipped (later, smaller steps may fit).
  2. Local search with the leftover budget: (a) any improving single move
     (non-hull jumps such as NAME->FULL included), (b) pairwise swaps: raise one
     item while lowering/dropping a cheaper-value one.
  3. Containment: a candidate with ``parent_key`` (or listed in another's
     ``children``) is *covered* when its container is packed at FULL; covered
     candidates contribute no cost and no value and are reported as dropped.

Guarantees: ``used_tokens <= budget`` always (header_tokens included);
deterministic (ties broken by key); ``pack_exact`` gives the true optimum for
small instances (tree-structured DP) and is used by the tests as a reference.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Mapping, Optional

from .models import Candidate, PackResult, Resolution

DEFAULT_WEIGHTS: dict[Resolution, float] = {
    Resolution.NAME: 0.15,
    Resolution.SIGNATURE: 0.5,
    Resolution.FULL: 1.0,
}
_EPS = 1e-12
ACTIVE_LIMIT = 160   # _improve works on at most this many best-scored items (+ the selected ones)


@dataclass
class _Item:
    idx: int
    cand: Candidate
    opts: list[tuple[Resolution, int, float]] = field(default_factory=list)  # asc cost
    parent: Optional[int] = None
    desc: list[int] = field(default_factory=list)  # all descendants
    children: list[int] = field(default_factory=list)


def _options(c: Candidate, weights, min_res, overhead) -> list[tuple[Resolution, int, float]]:
    raw = []
    for r in c.available():
        if r < min_res:
            continue
        cost = max(0, int(c.costs[r])) + overhead
        val = max(0.0, c.score) * float(weights.get(r, DEFAULT_WEIGHTS[r]))
        raw.append((r, cost, val))
    # Pareto filter: ascending cost, strictly ascending value
    raw.sort(key=lambda t: (t[1], -t[2], -int(t[0])))
    out: list[tuple[Resolution, int, float]] = []
    best = 0.0
    for r, cost, val in raw:
        if val > best + _EPS:
            out.append((r, cost, val))
            best = val
    return out


def _build(candidates, weights, min_res, overhead):
    """Return (items, skipped) ; skipped = candidates never considered."""
    items: list[_Item] = []
    skipped: list[Candidate] = []
    seen: dict[str, int] = {}
    for c in candidates:
        if c.key in seen:
            skipped.append(c)
            continue
        opts = _options(c, weights, min_res, overhead)
        if not opts:
            skipped.append(c)
            continue
        seen[c.key] = len(items)
        items.append(_Item(len(items), c, opts))
    # containment links
    for it in items:
        pk = it.cand.parent_key
        if pk is not None and pk in seen and seen[pk] != it.idx:
            it.parent = seen[pk]
    for it in items:
        for ck in it.cand.children:
            j = seen.get(ck)
            if j is not None and j != it.idx and items[j].parent is None:
                items[j].parent = it.idx
    # break cycles
    for it in items:
        slow, hops = it.parent, 0
        chain = {it.idx}
        while slow is not None:
            if slow in chain:
                it.parent = None
                break
            chain.add(slow)
            slow = items[slow].parent
            hops += 1
    for it in items:
        if it.parent is not None:
            items[it.parent].children.append(it.idx)
    for it in items:
        stack = list(it.children)
        while stack:
            j = stack.pop()
            it.desc.append(j)
            stack.extend(items[j].children)
        it.desc.sort()
    return items, skipped


class _State:
    def __init__(self, items: list[_Item], cap: int) -> None:
        self.items = items
        self.cap = cap
        self.lv = [-1] * len(items)
        self.cost = 0
        self.flat = all(it.parent is None and not it.children for it in items)

    def covered(self, i: int) -> bool:
        if self.flat:
            return False
        p = self.items[i].parent
        while p is not None:
            lv = self.lv[p]
            if lv >= 0 and self.items[p].opts[lv][0] == Resolution.FULL:
                return True
            p = self.items[p].parent
        return False

    def contrib(self, i: int) -> tuple[int, float]:
        lv = self.lv[i]
        if lv < 0 or self.covered(i):
            return 0, 0.0
        _, c, v = self.items[i].opts[lv]
        return c, v

    def affected(self, idxs) -> list[int]:
        s = set()
        for i in idxs:
            s.add(i)
            s.update(self.items[i].desc)
        return sorted(s)

    def delta(self, changes: dict[int, int]) -> tuple[int, float]:
        """(dcost, dvalue) of applying ``changes`` (idx -> new level); no mutation."""
        if self.flat:  # no containment anywhere: contributions are independent
            dc = 0
            dv = 0.0
            for i, l in changes.items():
                o = self.lv[i]
                opts = self.items[i].opts
                if o >= 0:
                    dc -= opts[o][1]
                    dv -= opts[o][2]
                if l >= 0:
                    dc += opts[l][1]
                    dv += opts[l][2]
            return dc, dv
        its = self.items
        if all(not its[i].desc for i in changes):
            # only leaves change: nobody's cover status moves, contributions are additive
            dc = 0
            dv = 0.0
            for i, l in changes.items():
                if self.covered(i):
                    continue
                opts = its[i].opts
                o = self.lv[i]
                if l >= 0:
                    dc += opts[l][1]
                    dv += opts[l][2]
                if o >= 0:
                    dc -= opts[o][1]
                    dv -= opts[o][2]
            return dc, dv
        aff = self.affected(changes)
        c0 = v0 = 0
        v0 = 0.0
        for i in aff:
            c, v = self.contrib(i)
            c0 += c
            v0 += v
        old = {i: self.lv[i] for i in changes}
        for i, l in changes.items():
            self.lv[i] = l
        c1 = 0
        v1 = 0.0
        for i in aff:
            c, v = self.contrib(i)
            c1 += c
            v1 += v
        for i, l in old.items():
            self.lv[i] = l
        return c1 - c0, v1 - v0

    def apply(self, changes: dict[int, int], dcost: int) -> None:
        for i, l in changes.items():
            self.lv[i] = l
        self.cost += dcost

    def total_value(self) -> float:
        return sum(self.contrib(i)[1] for i in range(len(self.items)))


def _hull_steps(it: _Item):
    """Upper-hull upgrade steps (eff, to_option_index) from 'omitted'."""
    steps = []
    cur_c, cur_v, cur_i = 0, 0.0, -1
    n = len(it.opts)
    while True:
        best = None
        for j in range(cur_i + 1, n):
            _, c, v = it.opts[j]
            dv, dc = v - cur_v, c - cur_c
            if dv <= _EPS:
                continue
            eff = math.inf if dc <= 0 else dv / dc
            if best is None or eff > best[0] + 1e-15 or (abs(eff - best[0]) <= 1e-15 and c >= it.opts[best[1]][1]):
                best = (eff, j)
        if best is None:
            break
        steps.append(best)
        cur_i = best[1]
        cur_c, cur_v = it.opts[cur_i][1], it.opts[cur_i][2]
    return steps


def _greedy(items: list[_Item], cap: int) -> _State:
    st = _State(items, cap)
    steps = []
    for it in items:
        for eff, j in _hull_steps(it):
            steps.append((-eff, it.cand.key, j, it.idx))
    steps.sort(key=lambda t: (t[0], t[1], t[2]))
    for _, _, j, i in steps:
        if st.lv[i] >= j or st.covered(i):
            continue
        dc, dv = st.delta({i: j})
        if dv > _EPS and st.cost + dc <= cap:
            st.apply({i: j}, dc)
    return st


def _greedy_alt(items: list[_Item], cap: int) -> _State:
    """Second start: absolute-efficiency order over *all* options (not only hull
    steps), each item taken at most once, highest value that still fits."""
    st = _State(items, cap)
    cands = []
    for it in items:
        for o, (_, c, v) in enumerate(it.opts):
            cands.append((-(v / c if c > 0 else math.inf), it.cand.key, o, it.idx))
    cands.sort(key=lambda t: (t[0], t[1], t[2]))
    for _, _, o, i in cands:
        if st.lv[i] >= 0 or st.covered(i):
            continue
        dc, dv = st.delta({i: o})
        if dv > _EPS and st.cost + dc <= cap:
            st.apply({i: o}, dc)
    return st


def _fill(st: _State, order: list[int]) -> None:
    items, cap = st.items, st.cap
    for i in order:
        if st.covered(i):
            continue
        best = None
        for o in range(len(items[i].opts)):
            if o == st.lv[i]:
                continue
            dc, dv = st.delta({i: o})
            if dv > _EPS and st.cost + dc <= cap and (best is None or (dv, -dc) > (best[0], -best[1])):
                best = (dv, dc, o)
        if best:
            st.apply({i: best[2]}, best[1])


def _clone(st: _State) -> _State:
    c = _State(st.items, st.cap)
    c.lv = list(st.lv)
    c.cost = st.cost
    return c


def _force(st: _State, i: int, o: int, order: list[int]) -> Optional[_State]:
    """Force item i to option o, evict cheapest-value-per-token items until it
    fits, then refill. Returns the new state or None."""
    items = st.items
    c = _clone(st)
    dc, _ = c.delta({i: o})
    c.apply({i: o}, dc)
    guard = 0
    while c.cost > c.cap and guard < len(items) * 3 + 5:
        guard += 1
        best = None
        for j in range(len(items)):
            if j == i or c.lv[j] < 0 or c.covered(j):
                continue
            for p in range(-1, c.lv[j]):
                dcj, dvj = c.delta({j: p})
                if dcj < 0:
                    ratio = -dvj / -dcj  # value lost per token freed (>=0)
                    key = (ratio, items[j].cand.key, p)
                    if best is None or key < best[0]:
                        best = (key, j, p, dcj)
        if best is None:
            return None
        c.apply({best[1]: best[2]}, best[3])
    if c.cost > c.cap:
        return None
    _fill(c, order)
    return c


def _improve(st: _State, max_passes: int = 12, K: int = 30) -> int:
    items, cap = st.items, st.cap
    n = len(items)
    heavy = n > 300
    if n > 2500:
        max_passes, K = 2, 8
    elif heavy:
        max_passes, K = 4, 15
    swap_iters = 60 if n <= 200 else (12 if n <= 1000 else 3)
    order = sorted(range(n), key=lambda i: (-items[i].cand.score, items[i].cand.key))
    if n > ACTIVE_LIMIT:
        # bounded neighbourhood: selected items + the best-scored others
        act = set(order[:ACTIVE_LIMIT]) | {i for i in range(n) if st.lv[i] >= 0}
        order = [i for i in order if i in act]
    active = sorted(order)
    moves = 0
    for _ in range(max_passes):
        changed = False
        # (a) single improving moves
        for i in order:
            if st.covered(i):
                continue
            best = None
            for o in range(len(items[i].opts)):
                if o == st.lv[i]:
                    continue
                dc, dv = st.delta({i: o})
                if dv > _EPS and st.cost + dc <= cap:
                    # prefer largest gain, then cheaper
                    if best is None or (dv, -dc) > (best[0], -best[1]):
                        best = (dv, dc, o)
            if best:
                st.apply({i: best[2]}, best[1])
                changed = True
                moves += 1
        # (b) pairwise swaps
        for _swap in range(swap_iters):
            ups = []
            downs = []
            for i in active:
                if st.covered(i):
                    continue
                for o in range(st.lv[i] + 1, len(items[i].opts)):
                    dc, dv = st.delta({i: o})
                    if dv > _EPS:
                        ups.append((-dv, items[i].cand.key, i, o))
                if st.lv[i] >= 0:
                    for o in range(-1, st.lv[i]):
                        dc, dv = st.delta({i: o})
                        if dc < 0:
                            downs.append((dv / dc if dc else math.inf, items[i].cand.key, i, o))
            ups.sort()
            # cheapest value lost per freed token first (dv<=0, dc<0 -> ratio small)
            downs.sort()
            best = None
            for _, _, i, o in ups[:K]:
                for _, _, j, p in downs[:K]:
                    if j == i:
                        continue
                    ch = {i: o, j: p}
                    dc, dv = st.delta(ch)
                    if dv > _EPS and st.cost + dc <= cap:
                        key = (dv, -dc)
                        if best is None or key > best[0]:
                            best = (key, ch, dc)
            if not best:
                # 1-up / 2-down swaps (frees more room for one big upgrade)
                dk = downs[:K]
                for _, _, i, o in ups[:K]:
                    for a in range(len(dk)):
                        for b in range(a + 1, len(dk)):
                            _, _, j, p = dk[a]
                            _, _, k, q = dk[b]
                            if len({i, j, k}) < 3:
                                continue
                            ch = {i: o, j: p, k: q}
                            dc, dv = st.delta(ch)
                            if dv > _EPS and st.cost + dc <= cap:
                                key = (dv, -dc)
                                if best is None or key > best[0]:
                                    best = (key, ch, dc)
            if not best:
                break
            st.apply(best[1], best[2])
            changed = True
            moves += 1
        # (c) ruin & recreate: force a big upgrade, evict cheap-value items
        if n <= 60:
            for _ in range(8):
                ups = []
                for i in active:
                    if st.covered(i):
                        continue
                    for o in range(st.lv[i] + 1, len(items[i].opts)):
                        dc, dv = st.delta({i: o})
                        if dv > _EPS and st.cost + dc > cap:
                            ups.append((-dv, items[i].cand.key, i, o))
                ups.sort()
                base = st.total_value()
                best = None
                for _, _, i, o in ups[:K]:
                    c2 = _force(st, i, o, order)
                    if c2 is not None:
                        v2 = c2.total_value()
                        if v2 > base + _EPS and (best is None or v2 > best[0]):
                            best = (v2, c2)
                if best is None:
                    break
                st.lv, st.cost = best[1].lv, best[1].cost
                changed = True
                moves += 1
        if not changed:
            break
    return moves


def _assemble(items, skipped, st_lv, cap_total, budget, header, candidates, extra=None) -> PackResult:
    st = _State(items, cap_total)
    st.lv = list(st_lv)
    chosen: list[tuple[Candidate, Resolution]] = []
    chosen_ids = set()
    used = 0
    value = 0.0
    for it in items:
        if st.lv[it.idx] >= 0 and not st.covered(it.idx):
            r, c, v = it.opts[st.lv[it.idx]]
            chosen.append((it.cand, r))
            chosen_ids.add(id(it.cand))
            used += c
            value += v
    chosen.sort(key=lambda t: (t[0].path, t[0].key))
    dropped = [c for c in candidates if id(c) not in chosen_ids]
    dist = {r.name: 0 for r in Resolution}
    for _, r in chosen:
        dist[r.name] += 1
    used_total = used + header
    stats = {
        "candidates": len(candidates),
        "selected": len(chosen),
        "dropped": len(dropped),
        "resolutions": dist,
        "budget": budget,
        "header_tokens": header,
        "content_tokens": used,
        "usage_ratio": (used_total / budget) if budget > 0 else 0.0,
        "total_value": value,
    }
    if extra:
        stats.update(extra)
    return PackResult(items=chosen, budget=budget, used_tokens=used_total, dropped=dropped, stats=stats)


def _empty(candidates, budget, header, **extra) -> PackResult:
    stats = {
        "candidates": len(candidates), "selected": 0, "dropped": len(candidates),
        "resolutions": {r.name: 0 for r in Resolution}, "budget": budget,
        "header_tokens": header, "content_tokens": 0, "usage_ratio": 0.0, "total_value": 0.0,
    }
    stats.update(extra)
    return PackResult(items=[], budget=budget, used_tokens=0, dropped=list(candidates), stats=stats)


def pack(
    candidates: list[Candidate],
    budget: int,
    overhead_per_item: int = 0,
    header_tokens: int = 0,
    min_resolution: Resolution = Resolution.NAME,
    weights: Optional[Mapping[Resolution, float]] = None,
    improve: bool = True,
) -> PackResult:
    """Greedy (hull) + local-search MCKP packer. See module docstring."""
    candidates = list(candidates)
    budget = int(budget)
    header = max(0, int(header_tokens))
    overhead = max(0, int(overhead_per_item))
    if budget <= 0 or header > budget or not candidates:
        return _empty(candidates, max(budget, 0), header, header_exceeds_budget=header > budget > 0)
    w = {**DEFAULT_WEIGHTS, **(weights or {})}
    cap = budget - header
    items, skipped = _build(candidates, w, Resolution(min_resolution), overhead)
    if not items:
        return _empty(candidates, budget, header)
    st = _greedy(items, cap)
    greedy_value = st.total_value()
    moves = 0
    if improve:
        moves = _improve(st)
        alt = _greedy_alt(items, cap)
        moves_alt = _improve(alt)
        if alt.total_value() > st.total_value() + _EPS:
            st = alt
            moves = moves_alt
    # safety net: never exceed (should hold by construction)
    assert st.cost <= cap
    return _assemble(items, skipped, st.lv, cap, budget, header, candidates,
                     {"greedy_value": greedy_value, "improve_moves": moves})


def pack_exact(
    candidates: list[Candidate],
    budget: int,
    overhead_per_item: int = 0,
    header_tokens: int = 0,
    min_resolution: Resolution = Resolution.NAME,
    weights: Optional[Mapping[Resolution, float]] = None,
    max_budget: int = 20000,
) -> PackResult:
    """Optimal packing by dynamic programming (tree-structured MCKP). Intended
    for small instances (~<=40 candidates, small budget); used as a test oracle."""
    candidates = list(candidates)
    budget = int(budget)
    header = max(0, int(header_tokens))
    overhead = max(0, int(overhead_per_item))
    if budget <= 0 or header > budget or not candidates:
        return _empty(candidates, max(budget, 0), header, exact=True)
    cap = budget - header
    if cap > max_budget:
        raise ValueError(f"pack_exact: budget {cap} exceeds max_budget {max_budget}")
    w = {**DEFAULT_WEIGHTS, **(weights or {})}
    items, skipped = _build(candidates, w, Resolution(min_resolution), overhead)
    if not items:
        return _empty(candidates, budget, header, exact=True)

    zero = [(0.0, ())] * (cap + 1)

    def conv(a, b):
        out = []
        for c in range(cap + 1):
            best = (-1.0, ())
            for x in range(c + 1):
                v = a[x][0] + b[c - x][0]
                if v > best[0] + _EPS:
                    best = (v, a[x][1] + b[c - x][1])
            out.append(best)
        return out

    def node(i: int):
        it = items[i]
        base = zero
        for ch in it.children:
            base = conv(base, node(ch))
        res = list(base)
        for o, (r, cost, val) in enumerate(it.opts):
            for c in range(cost, cap + 1):
                if r == Resolution.FULL:
                    cand = (val, ((i, o),))
                else:
                    b = base[c - cost]
                    cand = (val + b[0], ((i, o),) + b[1])
                if cand[0] > res[c][0] + _EPS:
                    res[c] = cand
        return res

    tot = zero
    for it in items:
        if it.parent is None:
            tot = conv(tot, node(it.idx))
    lv = [-1] * len(items)
    for i, o in tot[cap][1]:
        lv[i] = o
    return _assemble(items, skipped, lv, cap, budget, header, candidates, {"exact": True})
