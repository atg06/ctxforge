from ctxforge.models import (Candidate, FileIndex, PackResult, Reference, RepoIndex,
                             Resolution, SourceFile, Symbol)
from ctxforge.scanner import scan


def sym(path, q, name=None, **kw):
    name = name or q.split(".")[-1]
    return Symbol(Symbol.make_id(path, q), name, q, kw.get("kind", "function"), path,
                  kw.get("s", 1), kw.get("e", 3), f"def {name}():")


def test_resolution_order():
    assert Resolution.FULL > Resolution.SIGNATURE > Resolution.NAME
    assert Resolution.FULL.lower() is Resolution.SIGNATURE
    assert Resolution.NAME.lower() is None
    assert Resolution.NAME.higher() is Resolution.SIGNATURE
    assert Resolution.FULL.higher() is None


def test_symbol_id_and_line_count():
    s = sym("a/b.py", "Foo.bar", s=10, e=14)
    assert s.id == "a/b.py::Foo.bar" and s.line_count == 5


def test_sourcefile_lazy_read(minirepo):
    f = scan(minirepo)[0]
    assert f._text is None
    t = f.read_text()
    assert f._text == t and f.read_text() is t
    assert isinstance(f.lines(), list)


def test_repoindex_helpers(minirepo):
    files = {f.path: f for f in scan(minirepo)}
    idx = RepoIndex(root=minirepo)
    idx.add(FileIndex(files["src/pkg/util.py"], [sym("src/pkg/util.py", "helper")]))
    idx.add(FileIndex(files["src/main.py"], [sym("src/main.py", "add"), sym("src/main.py", "Calc.add", name="add")],
                      [Reference("src/main.py", None, "add", 3, "call")]))
    assert [s.id for s in idx.all_symbols()] == [
        "src/main.py::add", "src/main.py::Calc.add", "src/pkg/util.py::helper"]
    by = idx.symbols_by_name()
    assert len(by["add"]) == 2 and len(by["helper"]) == 1
    assert idx.symbol_by_id()["src/pkg/util.py::helper"].path == "src/pkg/util.py"


def test_candidate_available_and_pack_result():
    c = Candidate("k", "p.py", None, 1.0, costs={Resolution.FULL: 50, Resolution.NAME: 2},
                  texts={Resolution.FULL: "x", Resolution.NAME: "n", Resolution.SIGNATURE: "s"})
    assert c.available() == [Resolution.NAME, Resolution.FULL]
    r = PackResult(items=[(c, Resolution.NAME)], budget=10, used_tokens=2)
    assert r.used_tokens <= r.budget and r.dropped == [] and r.stats == {}
