"""OZ-005: Forge API + render tests (fixtures are copied to tmp_path)."""
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from ctxforge import parser as P
from ctxforge.api import Forge
from ctxforge.models import Resolution
from ctxforge.render import ELLIPSIS, FORMATS, RenderItem, RenderMeta, render
from ctxforge.tokens import get_tokenizer

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def repo(tmp_path):
    dst = tmp_path / "rankrepo"
    shutil.copytree(FIX / "rankrepo", dst)
    return str(dst)


@pytest.fixture
def forge(repo):
    return Forge(repo, backend="regex")


# ------------------------------------------------------------ tech debt (task 1)
def test_parser_resolve_imports_public_matches_build_index():
    from ctxforge.scanner import scan
    root = str(FIX / "polyglot")
    files = scan(root)
    ref = P.build_index(root, files, "regex")
    idx = {}
    raws = {}
    for sf in files:
        fi, raw = P.parse_file_raw(sf, "regex")
        idx[sf.path] = fi
        raws[sf.path] = raw
    P.resolve_imports(root, idx, raws)
    snap = lambda m: {p: [(e.target, e.resolved_path) for e in f.imports] for p, f in m.items()}  # noqa: E731
    assert snap(idx) == snap(ref.files)


def test_cache_no_private_parser_imports():
    src = (Path(__file__).parent.parent / "ctxforge" / "cache.py").read_text()
    assert "_parser._" not in src


# ----------------------------------------------------------------- english text
def test_rank_reasons_are_english(forge):
    ranked = forge.rank(query="token budget")
    text = " ".join(r for it in ranked for r in it.reasons)
    assert "BM25 match" in text
    for tr in ("eslesme", "cagir", "yapisal", "yayilim", "satirlar"):
        assert tr not in text


# ------------------------------------------------------------------ API basics
def test_index_scan_and_memoised(forge):
    idx = forge.index()
    assert idx is forge.index()
    assert len(idx.files) >= 10 and forge.info.files == len(idx.files)


def test_cache_second_instance_hits(repo):
    a = Forge(repo, backend="regex")
    a.index()
    assert a.info.cache_misses == a.info.files and a.info.cache_hits == 0
    b = Forge(repo, backend="regex")
    b.index()
    assert b.info.cache_hits == b.info.files and b.info.cache_misses == 0
    assert (Path(repo) / ".ctxforge" / "index.sqlite").exists()


def test_no_cache_creates_nothing(repo):
    f = Forge(repo, backend="regex", use_cache=False)
    f.index()
    assert not (Path(repo) / ".ctxforge").exists()
    assert f.info.cache_used is False


def test_not_a_directory(tmp_path):
    with pytest.raises(NotADirectoryError):
        Forge(str(tmp_path / "missing"))


def test_rank_files_absolute_and_relative(forge, repo):
    rel = forge.rank(files=["mylib/util.py"])
    ab = forge.rank(files=[str(Path(repo) / "mylib" / "util.py")])
    assert rel[0].key == ab[0].key
    assert "util.py" in rel[0].key


@pytest.mark.parametrize("fmt", FORMATS)
@pytest.mark.parametrize("budget", [200, 500, 1000, 4000, 20000])
def test_output_tokens_never_exceed_budget(forge, fmt, budget):
    out = forge.pack(query="token budget", budget=budget, format=fmt)
    real = forge.tokenizer.count(out.text)
    assert real == out.tokens <= budget
    assert out.result.used_tokens == real <= budget


def test_budget_guarantee_with_exact_style_tokenizer_and_many_queries(forge):
    tok = get_tokenizer("approx")
    for q in ["lru cache eviction", "auth tokens users", "http client server", "db connection queries", None]:
        for budget in (237, 777, 3001):
            out = forge.pack(query=q, budget=budget)
            assert tok.count(out.text) <= budget


def test_tiny_budget_yields_empty_not_overflow(forge):
    out = forge.pack(query="token", budget=5)
    assert out.text == "" and out.tokens == 0
    assert out.result.stats.get("header_exceeds_budget")


def test_query_includes_relevant_symbol(forge):
    out = forge.pack(query="token budget", budget=3000)
    assert "TokenBudget" in out.text
    assert "mylib/budget/budget.py" in out.text


def test_packed_items_have_ranked_and_result(forge):
    out = forge.pack(query="lru cache", budget=2000)
    assert out.ranked and out.result.items
    assert out.result.stats["selected"] == len(out.result.items)
    assert sum(out.result.stats["resolutions"].values()) == len(out.result.items)


def test_unknown_format_raises(forge):
    with pytest.raises(ValueError):
        forge.pack(query="x", format="yaml")


def test_repo_map_signatures_only(forge):
    out = forge.repo_map(1500)
    assert out.tokens <= 1500 and out.result.items
    assert all(r != Resolution.FULL for _, r in out.result.items)
    assert out.text.startswith("# ctxforge repository map")


def test_explain_rows(forge):
    rows = forge.explain(query="token budget", budget=1500, top=10)
    assert 0 < len(rows) <= 10
    assert [r.rank for r in rows] == list(range(1, len(rows) + 1))
    assert rows == sorted(rows, key=lambda r: -r.score) or all(
        rows[i].score >= rows[i + 1].score for i in range(len(rows) - 1))
    assert rows[0].resolution in ("full", "signature", "name")
    assert all(r.reasons for r in rows)
    assert any(r.resolution == "-" for r in forge.explain(query="token", budget=300, top=0))


def test_stats(forge):
    st = forge.stats()
    assert st["files"] > 5 and st["symbols"] > 10
    assert st["languages"]["python"]["files"] == st["files"] or "python" in st["languages"]
    assert 0 < len(st["most_central"]) <= 10
    assert st["cache"]["used"] is True


def test_diff_text_mode(forge):
    sym = next(s for s in forge.index().files["mylib/cache/lru.py"].symbols if s.kind in ("function", "method"))
    diff = (f"diff --git a/mylib/cache/lru.py b/mylib/cache/lru.py\n--- a/mylib/cache/lru.py\n"
            f"+++ b/mylib/cache/lru.py\n@@ -{sym.start_line},1 +{sym.start_line},1 @@\n-x\n+y\n")
    ranked = forge.rank(diff=diff)
    assert ranked[0].key.startswith("mylib/cache/lru.py")
    assert any(r.startswith("diff:") and "lines" in r for r in ranked[0].reasons)


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_git_diff_mode(tmp_path):
    root = tmp_path / "g"
    shutil.copytree(FIX / "rankrepo", root)
    run = lambda *a: subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *a],  # noqa: E731
                                    check=True, capture_output=True)
    run("init", "-q")
    run("add", "-A")
    run("commit", "-q", "-m", "init")
    p = root / "mylib" / "util.py"
    p.write_text(p.read_text() + "\n\ndef brand_new_helper():\n    return 42\n")
    f = Forge(str(root), backend="regex")
    ranked = f.rank(diff="git")
    assert ranked[0].key.startswith("mylib/util.py")
    out = f.pack(diff="git", budget=1500)
    assert "brand_new_helper" in out.text and out.tokens <= 1500


# ---------------------------------------------------------------------- render
def test_markdown_structure(forge):
    out = forge.pack(query="token budget", budget=3000)
    assert "## mylib/budget/budget.py" in out.text
    assert "```python" in out.text
    assert "lines " in out.text
    assert out.text.count("```") % 2 == 0


def test_markdown_signature_marker_and_order(forge):
    out = forge.pack(query="token budget", budget=1200)
    sigs = [(c, r) for c, r in out.result.items if r == Resolution.SIGNATURE and c.symbol_id]
    if sigs:
        assert ELLIPSIS in out.text and "signature)" in out.text
    # files appear by descending best score
    paths = [ln[3:] for ln in out.text.splitlines() if ln.startswith("## ")]
    best = {}
    for c, _ in out.result.items:
        best[c.path] = max(best.get(c.path, 0), c.score)
    assert [best[p] for p in paths] == sorted((best[p] for p in paths), reverse=True)


def test_symbols_sorted_by_line_within_file(forge):
    out = forge.pack(query="token budget", budget=4000, format="json")
    doc = json.loads(out.text)
    for f in doc["files"]:
        starts = [i["lines"][0] for i in f["items"] if i["lines"]]
        assert starts == sorted(starts)


def test_json_valid_and_structured(forge):
    out = forge.pack(query="lru cache", budget=2500, format="json")
    doc = json.loads(out.text)
    assert doc["query"] == "lru cache" and doc["budget"] == 2500
    it = doc["files"][0]["items"][0]
    assert {"id", "kind", "lines", "resolution", "score", "tokens", "reasons", "text"} <= set(it)
    assert it["resolution"] in ("full", "signature", "name")


def test_xml_parses_and_has_attrs(forge):
    out = forge.pack(query="lru cache", budget=2500, format="xml")
    root = ET.fromstring(out.text)
    assert root.tag == "context" and root.get("query") == "lru cache"
    syms = root.findall("./file/symbol")
    assert syms and all(s.get("id") and s.get("resolution") for s in syms)
    assert any(s.get("lines") for s in syms)


def test_xml_cdata_escapes_terminator_and_control_chars():
    it = RenderItem("a.py::f", "a.py", "python", Resolution.FULL, "x = ']]>'\x01\ny<z>&", 1.0,
                    "function", "a.py::f", 1, 2)
    root = ET.fromstring(render([it], "xml", RenderMeta(query='q "<&>"', budget=10)))
    assert root.find("./file/symbol").text == "x = ']]>'\ny<z>&"
    assert root.get("query") == 'q "<&>"'


def test_markdown_fence_longer_than_inner_backticks():
    it = RenderItem("a.md", "a.md", "markdown", Resolution.FULL, "```py\nx\n```", 1.0, "file", None, 1, 3)
    text = render([it], "markdown", RenderMeta())
    assert "````markdown" in text
