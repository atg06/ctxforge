"""OZ-004: multiple-choice knapsack packer."""
import random

import pytest

from ctxforge.models import Candidate, PackResult, Resolution
from ctxforge.packer import DEFAULT_WEIGHTS, pack, pack_exact

R = Resolution


def cand(key, score, name=2, sig=10, full=60, path=None, **kw):
    costs, texts = {}, {}
    for r, c in ((R.NAME, name), (R.SIGNATURE, sig), (R.FULL, full)):
        if c is not None:
            costs[r] = c
            texts[r] = "x"
    return Candidate(key, path or key.split("::")[0], None, score, costs=costs, texts=texts, **kw)


def rand_cands(seed, n=None, hierarchy=False):
    rng = random.Random(seed)
    n = n or rng.randint(3, 25)
    out = []
    for k in range(n):
        out.append(cand(f"f{k % 4}.py::s{k}", rng.random() * 10, rng.randint(1, 4),
                        rng.randint(5, 40), rng.randint(40, 300)))
    if hierarchy:
        for k in range(n):
            if k >= 4 and rng.random() < 0.5:
                out[k].parent_key = out[rng.randrange(0, 4)].key
    return out


def val(res: PackResult) -> float:
    return res.stats["total_value"]


# --------------------------------------------------------------- basics
def test_oz004_empty_input():
    r = pack([], 100)
    assert r.items == [] and r.used_tokens == 0 and r.stats["candidates"] == 0


@pytest.mark.parametrize("budget", [0, -5, 1])
def test_oz004_zero_and_tiny_budget(budget):
    cs = [cand("a.py::a", 5.0, name=2), cand("b.py::b", 4.0, name=3)]
    r = pack(cs, budget)
    assert r.used_tokens <= max(budget, 0)
    assert r.items == []
    assert len(r.dropped) == 2


def test_oz004_header_and_overhead_counted():
    cs = [cand("a.py::a", 5.0)]
    r = pack(cs, 100, overhead_per_item=3, header_tokens=20)
    assert r.used_tokens == 20 + r.stats["content_tokens"]
    (c, res), = r.items
    assert r.stats["content_tokens"] == c.costs[res] + 3


def test_oz004_header_larger_than_budget():
    r = pack([cand("a.py::a", 5.0)], 10, header_tokens=50)
    assert r.items == [] and r.used_tokens <= 10


def test_oz004_big_budget_everything_full():
    cs = [cand(f"p.py::s{i}", 1.0 + i) for i in range(5)]
    r = pack(cs, 10_000)
    assert all(res == R.FULL for _, res in r.items) and len(r.items) == 5
    assert r.dropped == []


def test_oz004_prefers_high_score_density():
    hi = cand("a.py::hi", 9.0, name=2, sig=8, full=40)
    lo = cand("b.py::lo", 1.0, name=2, sig=8, full=40)
    r = pack([lo, hi], 40)
    d = {c.key: res for c, res in r.items}
    assert d["a.py::hi"] == R.FULL and d.get("b.py::lo", R.NAME) < R.FULL


def test_oz004_min_resolution_respected():
    cs = [cand("a.py::a", 5.0), cand("b.py::b", 5.0)]
    r = pack(cs, 30, min_resolution=R.SIGNATURE)
    assert r.items and all(res >= R.SIGNATURE for _, res in r.items)


def test_oz004_missing_resolutions_only_present_used():
    c = Candidate("cfg.toml", "cfg.toml", None, 3.0, costs={R.FULL: 20}, texts={R.FULL: "x"})
    r = pack([c], 100)
    assert r.items == [(c, R.FULL)]
    r = pack([c], 10)
    assert r.items == []


def test_oz004_zero_score_not_packed():
    r = pack([cand("a.py::a", 0.0)], 100)
    assert r.items == []


def test_oz004_duplicate_keys_ignored_not_crashing():
    a, b = cand("a.py::a", 5.0), cand("a.py::a", 4.0)
    r = pack([a, b], 1000)
    assert len(r.items) == 1 and len(r.dropped) == 1


def test_oz004_custom_weights():
    c = cand("a.py::a", 1.0, name=1, sig=5, full=50)
    r = pack([c], 5, weights={R.NAME: 0.9})
    assert r.items == [(c, R.NAME)] or r.items == [(c, R.SIGNATURE)]


def test_oz004_stats_fields():
    cs = rand_cands(1, 12)
    r = pack(cs, 200)
    s = r.stats
    assert s["candidates"] == 12
    assert s["selected"] == len(r.items) and s["dropped"] == len(r.dropped)
    assert sum(s["resolutions"].values()) == s["selected"]
    assert 0.0 <= s["usage_ratio"] <= 1.0
    assert abs(s["total_value"] - sum(c.score * DEFAULT_WEIGHTS[res] for c, res in r.items)) < 1e-9
    assert {c.key for c, _ in r.items}.isdisjoint({c.key for c in r.dropped})
    assert len(r.items) + len(r.dropped) == 12


# --------------------------------------------------------------- guarantees
def test_oz004_deterministic_and_input_order_independent():
    cs = [cand(f"f.py::s{i}", 3.0) for i in range(8)]  # all ties
    a = pack(cs, 45)
    b = pack(list(reversed(cs)), 45)
    assert [(c.key, r) for c, r in a.items] == [(c.key, r) for c, r in b.items]
    assert [(c.key, r) for c, r in a.items] == [(c.key, r) for c, r in pack(cs, 45).items]


@pytest.mark.parametrize("seed", range(40))
def test_oz004_budget_never_exceeded_random(seed):
    rng = random.Random(seed)
    cs = rand_cands(seed, hierarchy=seed % 2 == 0)
    b = rng.randint(0, 900)
    oh, hd = rng.randint(0, 3), rng.randint(0, 30)
    r = pack(cs, b, overhead_per_item=oh, header_tokens=hd)
    assert r.used_tokens <= b
    if r.items:
        assert r.used_tokens == hd + sum(c.costs[res] + oh for c, res in r.items)


@pytest.mark.parametrize("seed", range(12))
def test_oz004_greedy_at_least_90pct_of_exact(seed):
    rng = random.Random(1000 + seed)
    cs = rand_cands(2000 + seed, rng.randint(5, 25))
    total_full = sum(c.costs[R.FULL] for c in cs)
    b = max(10, int(total_full * rng.choice([0.1, 0.25, 0.5])))
    b = min(b, 700)
    g, e = pack(cs, b), pack_exact(cs, b)
    assert g.used_tokens <= b and e.used_tokens <= b
    assert val(g) <= val(e) + 1e-9
    assert val(g) >= 0.90 * val(e)


def test_oz004_exact_beats_bruteforce_tiny():
    import itertools
    cs = [cand(f"p.py::s{i}", s, 1, 4, 9) for i, s in enumerate([3, 7, 2, 5])]
    best = 0.0
    for combo in itertools.product([None, R.NAME, R.SIGNATURE, R.FULL], repeat=4):
        cost = sum(c.costs[r] for c, r in zip(cs, combo) if r is not None)
        if cost <= 15:
            best = max(best, sum(c.score * DEFAULT_WEIGHTS[r] for c, r in zip(cs, combo) if r is not None))
    assert abs(val(pack_exact(cs, 15)) - best) < 1e-9


@pytest.mark.parametrize("seed", range(6))
def test_oz004_monotone_in_budget(seed):
    cs = rand_cands(300 + seed, 18, hierarchy=seed % 2 == 1)
    prev = -1.0
    for b in range(0, 700, 29):
        v = val(pack(cs, b))
        assert v >= prev - 1e-9, (seed, b)
        prev = v


# --------------------------------------------------------------- containment
def test_oz004_children_not_packed_under_full_parent():
    parent = cand("a.py", 10.0, name=1, sig=5, full=50)
    kids = [cand(f"a.py::m{i}", 1.0, 1, 4, 20, parent_key="a.py") for i in range(3)]
    r = pack([parent] + kids, 1000)
    d = {c.key: res for c, res in r.items}
    assert d["a.py"] == R.FULL
    assert not any(k.key in d for k in kids)
    assert r.used_tokens == 50


def test_oz004_children_field_equivalent_to_parent_key():
    parent = cand("a.py", 10.0, 1, 5, 50, children=["a.py::m0", "a.py::m1"])
    kids = [cand(f"a.py::m{i}", 1.0, 1, 4, 20) for i in range(2)]
    r = pack([parent] + kids, 1000)
    assert [(c.key, res) for c, res in r.items] == [("a.py", R.FULL)]


def test_oz004_children_used_when_parent_not_full():
    parent = cand("a.py", 0.5, name=1, sig=5, full=500)
    kids = [cand(f"a.py::m{i}", 8.0, 1, 4, 20, parent_key="a.py") for i in range(3)]
    r = pack([parent] + kids, 100)
    d = {c.key: res for c, res in r.items}
    assert d.get("a.py", R.NAME) < R.FULL
    assert all(d[k.key] == R.FULL for k in kids)


def test_oz004_containment_cycle_and_unknown_parent_safe():
    a = cand("a", 5.0, parent_key="b")
    b = cand("b", 5.0, parent_key="a")
    c = cand("c", 5.0, parent_key="ghost")
    r = pack([a, b, c], 1000)
    assert r.used_tokens <= 1000 and len(r.items) >= 1


@pytest.mark.parametrize("seed", range(8))
def test_oz004_hierarchy_greedy_close_to_exact(seed):
    cs = rand_cands(500 + seed, 14, hierarchy=True)
    b = 220
    g, e = pack(cs, b), pack_exact(cs, b)
    assert val(g) <= val(e) + 1e-9
    assert val(g) >= 0.90 * val(e)
    full_keys = {c.key for c, res in g.items if res == R.FULL}
    assert not any(c.parent_key in full_keys for c, _ in g.items)


def test_oz004_large_instance_fast_and_within_budget():
    import time
    cs = rand_cands(9, 3000)
    t0 = time.perf_counter()
    r = pack(cs, 20_000)
    assert time.perf_counter() - t0 < 10.0
    assert r.used_tokens <= 20_000 and r.stats["usage_ratio"] > 0.95
