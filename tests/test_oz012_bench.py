"""OZ-012: benchmark harness — metrics, gold matching, dataset schema, end to end."""
import json
import math
import os
from pathlib import Path

import pytest

from ctxforge import bench
from ctxforge.bench import (Case, budget_recall, case_metrics, default_rankers, first_ranks, load_cases,
                            match_gold, ndcg_at_k, recall_at_k, reciprocal_rank, run_benchmark)
from ctxforge.rank import RankConfig

ROOT = Path(__file__).resolve().parent.parent
STDLIB_CASES = ROOT / "benchmarks" / "stdlib" / "cases.jsonl"

FILES = {
    "auth/login.py": 'def sign_in(user, password):\n    """Check the password of a user."""\n    return check_password(user, password)\n\n'
                     'def check_password(user, password):\n    return user == password\n',
    "net/http_client.py": 'def fetch_url(url):\n    """Download a url and return the body."""\n    return url\n\n'
                          'class Downloader:\n    def get(self, url):\n        return fetch_url(url)\n',
    "util/text.py": 'def slugify(text):\n    """Turn text into a url slug."""\n    return text.lower().replace(" ", "-")\n',
}


def write_cases(path: Path, rows: list) -> str:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return str(path)


# ------------------------------------------------------------------ metrics
def test_recall_at_k_hand_computed():
    ranks = [1, 4, None, 12]            # 4 gold, found at ranks 1, 4, never, 12
    assert recall_at_k(ranks, 1) == 0.25
    assert recall_at_k(ranks, 5) == 0.5
    assert recall_at_k(ranks, 10) == 0.5
    assert recall_at_k(ranks, 20) == 0.75
    assert recall_at_k([], 5) == 0.0


def test_reciprocal_rank():
    assert reciprocal_rank([3, 7]) == pytest.approx(1 / 3)
    assert reciprocal_rank([None, 2]) == 0.5
    assert reciprocal_rank([None]) == 0.0


def test_ndcg_perfect_and_hand_computed():
    assert ndcg_at_k([1, 2]) == pytest.approx(1.0)
    # one gold at rank 3: dcg = 1/log2(4) = 0.5, ideal = 1/log2(2) = 1
    assert ndcg_at_k([3]) == pytest.approx(0.5)
    # gold at ranks 1 and 3: dcg = 1 + 0.5; ideal = 1 + 1/log2(3)
    assert ndcg_at_k([1, 3]) == pytest.approx(1.5 / (1 + 1 / math.log2(3)))
    # beyond k does not count
    assert ndcg_at_k([11], k=10) == 0.0
    assert ndcg_at_k([None, None]) == 0.0


def test_ndcg_never_exceeds_one():
    assert ndcg_at_k([1, 1, 1]) <= 1.0 + 1e-12


def test_budget_recall_counts_covered_gold():
    gold = ["a.py::f", "b.py::g", "c.py"]
    assert budget_recall(["a.py::f", "c.py::h"], gold) == pytest.approx(2 / 3)
    assert budget_recall(["c.py::h"], gold, file_match="exact") == 0.0
    assert budget_recall([], gold) == 0.0


def test_case_metrics_bundle():
    m = case_metrics(["x.py", "a.py::f", "y.py"], ["a.py::f", "z.py::q"])
    assert m["recall@1"] == 0.0 and m["recall@5"] == 0.5 and m["recall@20"] == 0.5
    assert m["mrr"] == 0.5
    assert "budget_recall" not in m
    assert case_metrics([], ["a.py"], covered_keys=["a.py"])["budget_recall"] == 1.0


# -------------------------------------------------------------- gold matching
def test_symbol_gold_requires_exact_key():
    assert match_gold("a.py::C.m", "a.py::C.m")
    assert not match_gold("a.py::C.m", "a.py::C")
    assert not match_gold("a.py::C.m", "a.py")
    assert not match_gold("a.py::C", "a.py::C.m")


def test_file_gold_matches_file_or_inner_symbol():
    assert match_gold("a.py", "a.py")
    assert match_gold("a.py", "a.py::f")
    assert not match_gold("a.py", "ab.py::f")
    assert not match_gold("a.py", "b/a.py")


def test_file_gold_exact_mode():
    assert match_gold("a.py", "a.py", "exact")
    assert not match_gold("a.py", "a.py::f", "exact")


def test_first_ranks_takes_first_match():
    keys = ["q.py", "a.py::f", "a.py::g", "b.py"]
    assert first_ranks(keys, ["a.py", "b.py", "nope.py"]) == [2, 4, None]
    assert first_ranks(keys, ["a.py"], "exact") == [None]


def test_key_normalisation():
    c = Case.from_dict({"id": "x", "repo": ".", "gold": ["./pkg\\mod.py::f"]})
    assert c.gold == ["pkg/mod.py::f"]


# ---------------------------------------------------------------- dataset io
def test_load_cases_validates(tmp_path):
    p = tmp_path / "c.jsonl"
    p.write_text('{"id":"a","repo":".","gold":["x.py"]}\n\n# comment\n{"id":"a","repo":".","gold":["y.py"]}\n')
    with pytest.raises(ValueError, match="duplicate"):
        load_cases(str(p))
    p.write_text('{"id":"a","repo":"."}\n')
    with pytest.raises(ValueError, match="gold"):
        load_cases(str(p))
    p.write_text('{"id":"a","repo":".","gold":[]}\n')
    with pytest.raises(ValueError, match="empty gold"):
        load_cases(str(p))
    p.write_text('{"id":"a","repo":".","gold":"x.py","kind":"semantic","extra":1}\n')
    (c,) = load_cases(str(p))
    assert c.gold == ["x.py"] and c.kind == "semantic" and c.meta == {"extra": 1}


# ------------------------------------------------------------------- stdlib
def test_stdlib_cases_schema():
    cases = load_cases(str(STDLIB_CASES))
    assert len(cases) >= 40
    kinds = {c.kind for c in cases}
    assert kinds == {"lexical", "semantic", "structural"}
    assert sum(c.kind == "semantic" for c in cases) >= 10
    for c in cases:
        assert c.repo.startswith("stdlib:")
        assert c.query or c.files or c.diff or c.meta.get("diff_symbols"), c.id
    meta = json.loads((STDLIB_CASES.parent / "meta.json").read_text(encoding="utf-8"))
    assert meta["total"] == len(cases)
    assert not list(STDLIB_CASES.parent.glob("*.md")) and not list((ROOT / "benchmarks").glob("*.md"))


def test_stdlib_gold_keys_exist_in_index():
    cases = load_cases(str(STDLIB_CASES))
    assert bench.validate_cases(cases, str(STDLIB_CASES)) == {}


def test_stdlib_spec_copies_modules(tmp_path):
    bench.copy_stdlib(["json", "csv"], str(tmp_path))
    assert (tmp_path / "json" / "decoder.py").is_file()
    assert (tmp_path / "csv.py").is_file()
    assert not any(p.name in ("test", "tests", "__pycache__") for p in tmp_path.rglob("*"))
    with pytest.raises(FileNotFoundError):
        bench.copy_stdlib(["definitely_not_a_module"], str(tmp_path))
    with pytest.raises(ValueError):
        bench.copy_stdlib(["../etc"], str(tmp_path))


# ---------------------------------------------------------------- end to end
@pytest.fixture
def fixture_bench(tmp_path):
    repo = tmp_path / "repo"
    for rel, text in FILES.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    rows = [
        {"id": "c1", "repo": "repo", "kind": "lexical", "query": "download a url",
         "gold": ["net/http_client.py::fetch_url"]},
        {"id": "c2", "repo": "repo", "kind": "lexical", "query": "check password of a user",
         "gold": ["auth/login.py"]},
        {"id": "c3", "repo": "repo", "kind": "semantic", "query": "slug", "gold": ["util/text.py::slugify"],
         "budget": 800},
        {"id": "c4", "repo": "repo", "kind": "structural", "files": ["net/http_client.py"],
         "gold": ["net/http_client.py::fetch_url"]},
    ]
    return write_cases(tmp_path / "cases.jsonl", rows)


def test_run_benchmark_end_to_end(fixture_bench):
    rep = run_benchmark(fixture_bench)
    assert rep.n_cases == 4
    (r,) = rep.results
    assert r.name == "hybrid"
    assert r.overall["cases"] == 4
    assert r.overall["recall@20"] == 1.0
    assert r.overall["mrr"] > 0.3
    assert r.overall["budget_recall"] == 1.0
    assert set(r.by_kind) == {"lexical", "semantic", "structural"}
    assert r.by_kind["lexical"]["cases"] == 2
    assert all(c.error is None and not c.missing_gold for c in r.cases)


def test_run_benchmark_is_deterministic(fixture_bench):
    a = run_benchmark(fixture_bench, rankers=default_rankers()).to_json(timings=False)
    b = run_benchmark(fixture_bench, rankers=default_rankers()).to_json(timings=False)
    assert a == b


def test_ablation_table_and_json(fixture_bench):
    rep = run_benchmark(fixture_bench, rankers=default_rankers())
    names = [r.name for r in rep.results]
    assert names[:3] == ["hybrid", "bm25", "ppr"]
    md = rep.to_markdown()
    assert "| ranker | n | R@1 |" in md and "## kind = semantic" in md
    for n in names:
        assert f"| {n} |" in md
    data = json.loads(rep.to_json())
    assert [r["name"] for r in data["rankers"]] == names
    assert data["n_cases"] == 4 and "recall@10" in data["rankers"][0]["overall"]


def test_custom_callable_ranker_and_missing_gold(tmp_path, fixture_bench):
    rows = [{"id": "m", "repo": "repo", "query": "x", "gold": ["nope.py::ghost"]},
            {"id": "n", "repo": "repo", "query": "x", "gold": ["util/text.py::slugify"]}]
    p = write_cases(tmp_path / "c2.jsonl", rows)
    rep = run_benchmark(p, rankers={"oracle": lambda forge, case: ["util/text.py::slugify"],
                                    "boom": lambda forge, case: 1 / 0})
    oracle, boom = rep.get("oracle"), rep.get("boom")
    assert oracle.cases[0].missing_gold == ["nope.py::ghost"]
    assert oracle.cases[1].metrics["recall@1"] == 1.0
    assert "budget_recall" not in oracle.cases[1].metrics
    assert boom.cases[1].error and boom.overall["recall@1"] == 0.0
    assert "Problem cases" in rep.to_markdown()


def test_diff_symbols_seed_a_synthetic_diff(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "m.py").write_text(FILES["net/http_client.py"])
    p = write_cases(tmp_path / "c.jsonl", [{"id": "d", "repo": "repo", "kind": "structural",
                                           "diff_symbols": ["m.py::fetch_url"], "gold": ["m.py::fetch_url"]}])
    rep = run_benchmark(p)
    assert rep.results[0].cases[0].metrics["recall@1"] == 1.0


def test_cli_main_writes_reports(fixture_bench, tmp_path, capsys):
    out_json, out_md = tmp_path / "o.json", tmp_path / "o.md"
    assert bench.main([fixture_bench, "--json", str(out_json), "--md", str(out_md)]) == 0
    assert json.loads(out_json.read_text())["n_cases"] == 4
    assert "## Overall" in out_md.read_text()
    assert "Overall" in capsys.readouterr().out
    assert bench.main([fixture_bench, "--validate"]) == 0


def test_repo_resolution_errors(tmp_path):
    from contextlib import ExitStack
    with ExitStack() as st:
        with pytest.raises(FileNotFoundError):
            bench.resolve_repo("no/such/dir", [str(tmp_path)], st)
        assert os.path.isdir(bench.resolve_repo("stdlib:csv", [], st))
