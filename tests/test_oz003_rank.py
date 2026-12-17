"""OZ-003: graph + rank tests (fixtures only)."""
import time
from pathlib import Path

import pytest

from ctxforge.graph import RepoGraph, build_graph
from ctxforge.models import (Candidate, FileIndex, ImportEdge, Reference, RepoIndex, Resolution,
                             SourceFile, Symbol)
from ctxforge.parser import build_index
from ctxforge.rank import (BM25, GitError, RankConfig, git_diff, pagerank, parse_unified_diff, rank,
                           tokenize, to_candidates)
from ctxforge.scanner import scan

FIX = Path(__file__).parent / "fixtures"
RANKREPO = str(FIX / "rankrepo")
POLY = str(FIX / "polyglot")


@pytest.fixture(scope="module")
def ridx():
    return build_index(RANKREPO, scan(RANKREPO), backend="regex")


@pytest.fixture(scope="module")
def pidx():
    return build_index(POLY, scan(POLY), backend="regex")


def _sym(idx, path, qual):
    return idx.files[path].symbols and next(s for s in idx.files[path].symbols if s.qualname == qual)


# ---------------------------------------------------------------- tokenization
def test_tokenize_camel_snake_kebab():
    assert tokenize("parseHTTPResponse") == ["pars", "http", "respons"] or \
        tokenize("parseHTTPResponse") == tokenize("parse_http_response")
    assert tokenize("token-budget_Manager") == tokenize("TokenBudgetManager")


def test_tokenize_numbers_split_and_lower():
    t = tokenize("utf8Decoder2")
    assert "8" in t and "2" in t and all(x == x.lower() for x in t)


def test_tokenize_stopwords_and_stemming():
    assert tokenize("the self cls return None") == []
    assert tokenize("budgets") == tokenize("budget")
    assert tokenize("caches") == tokenize("cache") == tokenize("cached")
    assert tokenize("using") == tokenize("used") == tokenize("uses")


# ---------------------------------------------------------------------- BM25
def test_bm25_prefers_rare_matching_doc():
    from collections import Counter
    docs = {"a": Counter({"cat": 3, "dog": 1}), "b": Counter({"dog": 5}), "c": Counter({"fish": 2})}
    sc, matched = BM25(docs).score(["cat"])
    assert list(sc) == ["a"] and matched["a"] == ["cat"]
    sc2, _ = BM25(docs).score(["dog"])
    assert sc2["b"] > sc2["a"]


def test_bm25_length_normalisation():
    from collections import Counter
    docs = {"short": Counter({"x": 1, "y": 1}), "long": Counter({"x": 1, "z": 50})}
    sc, _ = BM25(docs).score(["x"])
    assert sc["short"] > sc["long"]


# ------------------------------------------------------------------ PageRank
def test_pagerank_sums_to_one_and_converges():
    adj = {"a": {"b": 1.0}, "b": {"c": 1.0}, "c": {"a": 1.0, "d": 1.0}, "d": {}}
    r = pagerank(adj, None)
    assert abs(sum(r.scores.values()) - 1.0) < 1e-9
    assert r.converged and r.iterations < 100


def test_personalised_pagerank_favours_seed_and_sums_to_one():
    adj = {"a": {"b": 1.0}, "b": {"a": 1.0}, "c": {"d": 1.0}, "d": {"c": 1.0}}
    r = pagerank(adj, {"a": 1.0})
    assert abs(sum(r.scores.values()) - 1.0) < 1e-9
    assert r.scores["a"] > r.scores["c"] and r.scores["b"] > r.scores["d"]


def test_pagerank_empty_and_max_iter():
    assert pagerank({}).scores == {}
    r = pagerank({"a": {"b": 1}, "b": {"a": 1}}, {"a": 1}, max_iter=1, tol=1e-30)
    assert r.iterations == 1 and not r.converged


# --------------------------------------------------------------------- graph
def test_graph_edge_kinds(ridx):
    g = build_graph(ridx)
    assert "mylib/budget/budget.py::TokenBudget" in g.out["mylib/budget/budget.py"]
    m = "mylib/budget/budget.py::TokenBudget.spend"
    assert "mylib/budget/budget.py::TokenBudget" in g.out[m]
    assert "mylib/budget/budget.py" in g.out["mylib/budget/packing.py"]


def test_graph_callers_and_reference_weights(ridx):
    g = build_graph(ridx)
    cc = "mylib/budget/budget.py::count_tokens"
    callers = [c for c, _, _ in g.callers(cc)]
    assert "mylib/budget/packing.py::pack_snippets" in callers
    assert g.in_degree(cc) >= 1


def test_graph_duplicate_name_weight_split_and_preference():
    def mk(path, text, syms, refs, imports=()):
        sf = SourceFile(path, path, "python", len(text), 0.0, "x", _text=text)
        fi = FileIndex(sf, syms, refs, list(imports))
        return fi
    sa = Symbol("a.py::helper", "helper", "helper", "function", "a.py", 1, 1, "def helper():")
    sb = Symbol("b.py::helper", "helper", "helper", "function", "b.py", 1, 1, "def helper():")
    sc = Symbol("c.py::helper", "helper", "helper", "function", "c.py", 1, 1, "def helper():")
    su = Symbol("u.py::use", "use", "use", "function", "u.py", 1, 1, "def use():")
    sv = Symbol("v.py::use2", "use2", "use2", "function", "v.py", 1, 1, "def use2():")
    idx = RepoIndex("/x")
    idx.add(mk("a.py", "def helper(): pass", [sa], []))
    idx.add(mk("b.py", "def helper(): pass", [sb], []))
    idx.add(mk("c.py", "def helper(): pass", [sc], []))
    idx.add(mk("u.py", "def use(): helper()", [su], [Reference("u.py", "u.py::use", "helper", 1, "call")],
               [ImportEdge("u.py", "a", "a.py")]))
    idx.add(mk("v.py", "def use2(): helper()", [sv], [Reference("v.py", "v.py::use2", "helper", 1, "call")]))
    g = build_graph(idx)
    assert set(g.out["u.py::use"]) == {"a.py::helper"}          # imported def preferred
    assert len(g.out["v.py::use2"]) == 3                        # ambiguous: split
    w = list(g.out["v.py::use2"].values())
    assert abs(w[0] - 1 / 3) < 1e-9


# ---------------------------------------------------------------------- diff
DIFF = """diff --git a/mylib/budget/budget.py b/mylib/budget/budget.py
index 111..222 100644
--- a/mylib/budget/budget.py
+++ b/mylib/budget/budget.py
@@ -12,0 +13,2 @@ class TokenBudget:
+        x = 1
+        y = 2
@@ -20 +22 @@ def f
-old
+new
@@ -30,2 +30,0 @@ def g
-gone
-gone2
diff --git a/old.py b/old.py
deleted file mode 100644
--- a/old.py
+++ /dev/null
@@ -1,3 +0,0 @@
-a
"""


def test_parse_unified_diff():
    d = parse_unified_diff(DIFF)
    assert d == {"mylib/budget/budget.py": [(13, 14), (22, 22), (30, 30)]}
    assert parse_unified_diff("") == {}


def test_git_diff_errors(tmp_path):
    with pytest.raises(GitError):
        git_diff(str(tmp_path))


def test_diff_seed_makes_changed_symbol_first(ridx):
    s = _sym(ridx, "mylib/db/connection.py", "ConnectionPool.release")
    diff = f"--- a/x\n+++ b/mylib/db/connection.py\n@@ -{s.start_line},1 +{s.start_line},1 @@\n-a\n+b\n"
    r = rank(ridx, diff=diff)
    assert r[0].key == s.id
    assert any(x.startswith("diff:") and f"{s.start_line}" in x for x in r[0].reasons)


# ------------------------------------------------------------------- ranking
def test_query_token_budget_top3(ridx):
    r = rank(ridx, query="token budget")
    top = [i.key for i in r[:3]]
    assert all(k.startswith("mylib/budget/") for k in top), top
    assert any("::" in k for k in top)
    assert r[0].reasons[0].startswith("BM25 match: 'token budget'")


def test_query_ranks_relevant_over_irrelevant(ridx):
    r = rank(ridx, query="lru cache eviction")
    keys = [i.key for i in r]
    assert keys.index("mylib/cache/lru.py::LRUCache") < keys.index("mylib/http/client.py::fetch_url")


def test_callers_rise_via_propagation(ridx):
    base = {i.key: n for n, i in enumerate(rank(ridx))}
    seed = "mylib/budget/budget.py"
    r = rank(ridx, files=[seed])
    pos = {i.key: n for n, i in enumerate(r)}
    caller = "mylib/budget/packing.py::pack_snippets"
    assert pos[caller] < pos["mylib/util.py::chunked"]
    assert pos[caller] < base[caller] or pos[caller] <= 5
    it = next(i for i in r if i.key == caller)
    assert any("PageRank" in x or "call" in x for x in it.reasons)


def test_callers_reason_text(ridx):
    cc = "mylib/budget/budget.py::count_tokens"
    r = rank(ridx, diff={"mylib/budget/packing.py": [(5, 14)]})
    it = next(i for i in r if i.key == cc)
    assert any(x.startswith("caller:") or x.startswith("callee:") for x in it.reasons)


def test_files_seed(ridx):
    r = rank(ridx, files=["mylib/http/client.py"])
    assert r[0].key == "mylib/http/client.py"
    assert "file" in r[0].reasons[0]


def test_repo_map_mode_global_and_explained(ridx):
    r = rank(ridx)
    assert r and all(i.reasons for i in r)
    assert all(i.score > 0 for i in r)
    pos = {i.key: n for n, i in enumerate(r)}
    assert pos["mylib/budget/budget.py::count_tokens"] < pos["mylib/util.py::chunked"]


def test_all_reasons_filled_with_query(ridx):
    assert all(i.reasons and all(isinstance(x, str) and x for x in i.reasons)
               for i in rank(ridx, query="database connection pool"))


def test_determinism(ridx):
    a = rank(ridx, query="session login password")
    b = rank(ridx, query="session login password")
    assert [(i.key, i.score, i.reasons) for i in a] == [(i.key, i.score, i.reasons) for i in b]


def test_empty_repo():
    assert rank(RepoIndex(root="/nowhere")) == []
    assert rank(RepoIndex(root="/nowhere"), query="x") == []
    assert to_candidates(RepoIndex(root="/nowhere"), []) == []


def test_unknown_query_falls_back_to_structure(ridx):
    r = rank(ridx, query="zzzqqq nonexistentterm")
    assert r and r[0].reasons


def test_limit_config(ridx):
    assert len(rank(ridx, config=RankConfig(limit=5))) == 5


def test_polyglot_runs(pidx):
    r = rank(pidx, query="user model")
    assert r and all(i.reasons for i in r)


# ---------------------------------------------------------------- candidates
def test_to_candidates_resolutions_and_containment(ridx):
    r = rank(ridx, query="token budget")
    cands = to_candidates(ridx, r)
    by = {c.key: c for c in cands}
    c = by["mylib/budget/budget.py::TokenBudget.spend"]
    assert isinstance(c, Candidate)
    assert set(c.available()) == {Resolution.FULL, Resolution.SIGNATURE, Resolution.NAME}
    assert "def spend" in c.texts[Resolution.FULL] and "raise ValueError" in c.texts[Resolution.FULL]
    assert c.texts[Resolution.SIGNATURE].startswith("def spend(self, tokens):")
    assert "Consume tokens from the budget." in c.texts[Resolution.SIGNATURE]
    assert c.texts[Resolution.NAME] == f"method spend  # mylib/budget/budget.py:{c.texts[Resolution.NAME].rsplit(':', 1)[1]}"
    assert c.costs[Resolution.FULL] > c.costs[Resolution.SIGNATURE] > c.costs[Resolution.NAME] > 0
    assert c.parent_key == "mylib/budget/budget.py::TokenBudget"
    assert by["mylib/budget/budget.py::TokenBudget"].parent_key == "mylib/budget/budget.py"
    assert "mylib/budget/budget.py::TokenBudget.spend" in by["mylib/budget/budget.py::TokenBudget"].children
    f = by["mylib/budget/budget.py"]
    assert f.symbol_id is None and "defines:" in f.texts[Resolution.SIGNATURE]
    assert all(c.reasons and c.score > 0 for c in cands)


def test_to_candidates_custom_tokenizer(ridx):
    class T:
        name, exact = "t", True
        def count(self, text):
            return 7
    cands = to_candidates(ridx, rank(ridx)[:3], T())
    assert all(v == 7 for c in cands for v in c.costs.values())


# --------------------------------------------------------------- performance
def _synthetic(nfiles=20, per=100):
    idx = RepoIndex(root="/syn")
    names = [f"f{i}_sym{j}" for i in range(nfiles) for j in range(per)]
    for i in range(nfiles):
        lines, syms, refs = [], [], []
        for j in range(per):
            ln = j * 3 + 1
            nm = f"f{i}_sym{j}"
            lines += [f"def {nm}(a):", f"    return {names[(i * 7 + j * 13 + 1) % len(names)]}(a)", ""]
            syms.append(Symbol(f"p{i}.py::{nm}", nm, nm, "function", f"p{i}.py", ln, ln + 1, f"def {nm}(a):"))
            for k in (3, 11):
                refs.append(Reference(f"p{i}.py", f"p{i}.py::{nm}", names[(i * 31 + j * k + 5) % len(names)], ln + 1, "call"))
        text = "\n".join(lines)
        sf = SourceFile(f"p{i}.py", f"p{i}.py", "python", len(text), 0.0, "x", _text=text)
        idx.add(FileIndex(sf, syms, refs, []))
    return idx


def test_2000_node_performance():
    idx = _synthetic()
    t = time.time()
    r = rank(idx, query="sym7 f3", files=["p1.py"])
    dt = time.time() - t
    assert len(r) >= 2000
    assert dt < 2.0, dt
