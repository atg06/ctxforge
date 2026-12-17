"""OZ-011: qualified reference resolution (self/this, aliases, type hints, inheritance)."""
import shutil
from pathlib import Path

import pytest

from ctxforge import cache as C
from ctxforge import parser
from ctxforge.graph import INHERITS, REFERENCES, build_graph
from ctxforge.models import EXTERNAL, Reference
from ctxforge.parser import (BUILTIN_METHOD_NAMES, _clean_type, _import_aliases, build_index,
                             resolve_references, treesitter_available)
from ctxforge.scanner import scan

FIX = Path(__file__).parent / "fixtures" / "resolve"

BACKENDS = [
    "regex",
    pytest.param("treesitter", marks=pytest.mark.skipif(not treesitter_available(),
                                                        reason="tree-sitter-language-pack not installed")),
]


@pytest.fixture(params=BACKENDS)
def backend(request):
    return request.param


def _build(lang, backend):
    root = str(FIX / lang)
    return build_index(root, scan(root), backend=backend)


@pytest.fixture
def py(backend):
    return _build("py", backend)


@pytest.fixture
def ts(backend):
    return _build("ts", backend)


@pytest.fixture
def go(backend):
    return _build("go", backend)


@pytest.fixture
def java(backend):
    return _build("java", backend)


def refs(idx, path, name, qualifier=None, src=None):
    out = []
    for r in idx.files[path].references:
        if r.name != name:
            continue
        if qualifier is not None and r.qualifier != qualifier:
            continue
        if src is not None and (r.src_symbol or "").split("::")[-1] != src:
            continue
        out.append(r)
    return out


def one(idx, path, name, qualifier=None, src=None):
    got = refs(idx, path, name, qualifier, src)
    assert len(got) >= 1, f"no ref {qualifier}.{name} in {path} (src={src})"
    resolved = {r.resolved for r in got}
    assert len(resolved) == 1, resolved
    return got[0]


# ---------------------------------------------------------------- python
def test_py_self_method_in_base_chain(py):
    assert one(py, "app.py", "helper", "self", "Service.go").resolved == "models.py::Base.helper"


def test_py_self_method_prefers_direct_base_over_sibling_class(py):
    # Dog.speak, not Cat.speak (same name, other class)
    assert one(py, "app.py", "speak", "self", "Service.go").resolved == "models.py::Dog.speak"


def test_py_super_skips_own_class(py):
    assert one(py, "app.py", "run", "super", "Service.go").resolved == "models.py::Dog.run"
    assert one(py, "models.py", "run", "super", "Dog.run").resolved == "models.py::Base.run"


def test_py_param_annotation_type_hint(py):
    # c: Client -> Client.get, never Cache.get
    assert one(py, "app.py", "get", "c", "build").resolved == "client.py::Client.get"


def test_py_local_assignment_type_hint(py):
    assert one(py, "app.py", "get", "k", "build").resolved == "client.py::Cache.get"
    assert one(py, "app.py", "speak", "d", "build").resolved == "models.py::Dog.speak"


def test_py_instance_attribute_types(py):
    assert one(py, "app.py", "get", "self.c", "Service.go").resolved == "client.py::Client.get"
    assert one(py, "app.py", "close", "self.cache", "Service.go").resolved == "client.py::Cache.close"


def test_py_module_alias(py):
    assert one(py, "app.py", "slugify", "tx", "Service.go").resolved == "util/text.py::slugify"


def test_py_from_import_alias_unqualified_call(py):
    r = one(py, "app.py", "slug", None, "Service.go")
    assert r.qualifier is None and r.resolved == "util/text.py::slugify"


def test_py_class_static_call(py):
    assert one(py, "app.py", "fmt", "Formatter", "Service.go").resolved == "util/text.py::Formatter.fmt"


def test_py_external_module_marked(py):
    r = one(py, "app.py", "join", "os.path", "Service.go")
    assert r.resolved == EXTERNAL


# ---------------------------------------------------------------- typescript
def test_ts_this_and_inherited(ts):
    assert one(ts, "app.ts", "speak", "this", "Service.go").resolved == "models.ts::Dog.speak"
    assert one(ts, "app.ts", "helper", "this", "Service.go").resolved == "models.ts::Base.helper"
    assert one(ts, "app.ts", "run", "super", "Service.go").resolved == "models.ts::Dog.run"


def test_ts_constructor_parameter_property_and_field_types(ts):
    assert one(ts, "app.ts", "get", "this.client", "Service.go").resolved == "client.ts::Client.get"
    assert one(ts, "app.ts", "close", "this.cache", "Service.go").resolved == "client.ts::Cache.close"


def test_ts_namespace_and_named_alias_imports(ts):
    assert one(ts, "app.ts", "slugify", "util", "Service.go").resolved == "util.ts::slugify"
    assert one(ts, "app.ts", "slug", None, "Service.go").resolved == "util.ts::slugify"


def test_ts_type_hints_param_new_and_annotation(ts):
    assert one(ts, "app.ts", "get", "c", "build").resolved == "client.ts::Client.get"
    assert one(ts, "app.ts", "speak", "d", "build").resolved == "models.ts::Dog.speak"
    assert one(ts, "app.ts", "get", "k", "build").resolved == "client.ts::Cache.get"


def test_ts_external_and_globals(ts):
    assert one(ts, "app.ts", "join", "path", "Service.go").resolved == EXTERNAL
    assert one(ts, "app.ts", "log", "console", "Service.go").resolved == EXTERNAL


# ---------------------------------------------------------------- go
def test_go_receiver_field_and_package_function(go):
    assert one(go, "main.go", "Get", "s.st", "Server.Run").resolved == "store/store.go::Store.Get"
    assert one(go, "main.go", "Helper", "store", "Server.Run").resolved == "store/cache.go::Helper"
    assert one(go, "main.go", "Println", "fmt", "Server.Run").resolved == EXTERNAL


def test_go_var_and_constructor_hints_pick_right_type(go):
    # Store.Get vs Cache.Get share a name; the local type decides
    assert one(go, "main.go", "Get", "c", "main").resolved == "store/cache.go::Cache.Get"
    assert one(go, "main.go", "Get", "st", "main").resolved == "store/store.go::Store.Get"


def test_go_embedded_struct_promotes_methods(go):
    assert one(go, "main.go", "Run", "a", "Admin.Reset").resolved == "main.go::Server.Run"
    assert ("main.go::Admin", "main.go::Server") in go.inherit_edges


def test_go_param_type_and_same_package_method(go):
    assert one(go, "main.go", "Put", "c", "Admin.Reset").resolved == "store/cache.go::Cache.Put"
    assert one(go, "main.go", "Stop", "s", "Server.Run").resolved == "main.go::Server.Stop"


# ---------------------------------------------------------------- java
def test_java_this_super_and_inherited(java):
    p = "com/app/Service.java"
    assert one(java, p, "speak", "this", "Service.go").resolved == "com/app/Dog.java::Dog.speak"
    assert one(java, p, "helper", "this", "Service.go").resolved == "com/app/Base.java::Base.helper"
    assert one(java, p, "run", "super", "Service.go").resolved == "com/app/Dog.java::Dog.run"


def test_java_field_param_and_local_types(java):
    p = "com/app/Service.java"
    assert one(java, p, "get", "this.client", "Service.go").resolved == "com/app/Client.java::Client.get"
    assert one(java, p, "close", "this.cache", "Service.go").resolved == "com/app/Cache.java::Cache.close"
    assert one(java, p, "get", "c", "Service.build").resolved == "com/app/Client.java::Client.get"
    assert one(java, p, "get", "k", "Service.build").resolved == "com/app/Cache.java::Cache.get"
    assert one(java, p, "speak", "d", "Service.build").resolved == "com/app/Dog.java::Dog.speak"


def test_java_import_static_call_and_system_external(java):
    p = "com/app/Service.java"
    assert one(java, p, "slugify", "Text", "Service.go").resolved == "com/app/util/Text.java::Text.slugify"
    assert one(java, p, "println", "System.out", "Service.go").resolved == EXTERNAL


# ---------------------------------------------------------------- inheritance edges / graph
@pytest.mark.parametrize("lang,base,sub", [
    ("py", "models.py::Base", "app.py::Service"),
    ("ts", "models.ts::Base", "app.ts::Service"),
    ("java", "com/app/Base.java::Base", "com/app/Service.java::Service"),
])
def test_inherits_edges_class_and_override(backend, lang, base, sub):
    idx = _build(lang, backend)
    g = build_graph(idx)
    pairs = {(s, d) for s, d in idx.inherit_edges}
    dog = base.replace("Base", "Dog")
    assert (dog, base) in pairs                                   # Dog -> Base
    assert (sub, dog) in pairs                                    # Service -> Dog
    assert (dog + ".run", base + ".run") in pairs                 # override -> overridden
    assert INHERITS in g.kinds[(dog, base)]
    assert INHERITS in g.kinds[(dog + ".run", base + ".run")]
    assert (dog + ".speak", base + ".speak") not in pairs         # no such base method


def test_graph_resolved_edge_goes_only_to_the_right_class(py):
    g = build_graph(py)
    build = "app.py::build"
    assert REFERENCES in g.kinds[(build, "client.py::Client.get")]
    assert REFERENCES in g.kinds[(build, "client.py::Cache.get")]
    assert (build, "models.py::Cat.speak") not in g.kinds        # name-match would have linked it
    assert (build, "models.py::Dog.speak") in g.kinds


def test_graph_resolved_weight_beats_fallback(py):
    g = build_graph(py)
    # self.speak() resolved to Dog.speak: single definite edge with boosted weight
    w = g.out["app.py::Service.go"]["models.py::Dog.speak"]
    assert w > 1.0
    assert "models.py::Cat.speak" not in g.out["app.py::Service.go"]


def test_graph_external_references_make_no_edges(py):
    g = build_graph(py)
    # os.path.join must not link to any repo symbol named join/path
    assert not [d for d in g.out["app.py::Service.go"] if d.endswith("::join")]


# ---------------------------------------------------------------- misc / robustness
def test_clean_type_unwraps_and_rejects():
    assert _clean_type("Optional[Foo]") == "Foo"
    assert _clean_type("Foo | None") == "Foo"
    assert _clean_type("*store.Store") == "store.Store"
    assert _clean_type("List[Foo]") == "List"
    assert _clean_type("Foo[]") is None
    assert _clean_type("map[string]int") is None
    assert _clean_type("A | B") is None
    assert _clean_type("'Foo'") == "Foo"


def test_import_alias_statement_parsers():
    assert ("c", "a.b", "") in _import_aliases("python", "import a.b as c")
    assert ("z", "x", "y") in _import_aliases("python", "from x import (\n  y as z,\n  w\n)")
    assert ("w", "x", "w") in _import_aliases("python", "from x import (y as z, w)")
    assert ("x", ".", "x") in _import_aliases("python", "from . import x")
    assert ("ns", "./m", "") in _import_aliases("typescript", "import * as ns from './m'")
    assert ("b", "./m", "a") in _import_aliases("typescript", "import {a as b, c} from './m'")
    assert ("D", "./m", "default") in _import_aliases("javascript", "import D, {e} from './m'")
    assert ("yaml", "gopkg.in/yaml.v3", "") in _import_aliases("go", 'import "gopkg.in/yaml.v3"')
    assert ("s", "x/y/z", "") in _import_aliases("go", 'import (\n\ts "x/y/z"\n)')
    assert ("Foo", "a.b.Foo", "Foo") in _import_aliases("java", "import a.b.Foo;")


def test_same_method_name_in_two_classes_python_tmp(tmp_path, backend):
    (tmp_path / "a.py").write_text(
        "class A:\n    def run(self):\n        return 1\n\n    def go(self):\n        return self.run()\n\n\n"
        "class B:\n    def run(self):\n        return 2\n\n    def go(self):\n        return self.run()\n")
    root = str(tmp_path)
    idx = build_index(root, scan(root), backend=backend)
    assert one(idx, "a.py", "run", "self", "A.go").resolved == "a.py::A.run"
    assert one(idx, "a.py", "run", "self", "B.go").resolved == "a.py::B.run"


def test_relative_import_and_from_package_submodule(tmp_path, backend):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "helpers.py").write_text("def build():\n    return 1\n")
    (tmp_path / "pkg" / "other.py").write_text("def build():\n    return 2\n")
    (tmp_path / "pkg" / "main.py").write_text(
        "from . import helpers\nfrom .other import build as ob\n\n\ndef run():\n    helpers.build()\n    return ob()\n")
    root = str(tmp_path)
    idx = build_index(root, scan(root), backend=backend)
    assert one(idx, "pkg/main.py", "build", "helpers", "run").resolved == "pkg/helpers.py::build"
    assert one(idx, "pkg/main.py", "ob", None, "run").resolved == "pkg/other.py::build"


def test_cyclic_inheritance_does_not_hang(tmp_path, backend):
    (tmp_path / "c.py").write_text(
        "class A(B):\n    def f(self):\n        return self.missing()\n\n\nclass B(A):\n    pass\n")
    root = str(tmp_path)
    idx = build_index(root, scan(root), backend=backend)
    assert one(idx, "c.py", "missing", "self", "A.f").resolved is None


def test_resolution_is_idempotent_and_off_switch(py, monkeypatch):
    before = [(r.src_path, r.line, r.name, r.resolved) for fi in py.files.values() for r in fi.references]
    resolve_references(py)
    again = [(r.src_path, r.line, r.name, r.resolved) for fi in py.files.values() for r in fi.references]
    assert before == again
    monkeypatch.setenv("CTXFORGE_NO_RESOLVE", "1")
    resolve_references(py)
    assert all(r.resolved is None for fi in py.files.values() for r in fi.references)
    assert py.inherit_edges == []
    monkeypatch.delenv("CTXFORGE_NO_RESOLVE")
    resolve_references(py)
    assert [(r.src_path, r.line, r.name, r.resolved) for fi in py.files.values() for r in fi.references] == before


def test_reference_model_is_backward_compatible():
    r = Reference("a.py", None, "f", 1)
    assert r.qualifier is None and r.resolved is None and r.qtype is None
    r2 = Reference("a.py", None, "f", 1, "name", resolved="x::y")   # `resolved` is derived: not compared
    assert r == r2
    assert BUILTIN_METHOD_NAMES  # exported helper set


def test_cache_roundtrip_keeps_qualifiers_and_reresolves(tmp_path, backend):
    root = tmp_path / "repo"
    shutil.copytree(FIX / "py", root)
    files = scan(str(root))
    cp = str(tmp_path / "cache.sqlite")
    idx1, _ = C.load_or_build(str(root), files, backend, cache_path=cp)
    idx2, st = C.load_or_build(str(root), scan(str(root)), backend, cache_path=cp)
    assert st.hits == len(files) and st.misses == 0
    for p, fi in idx1.files.items():
        a = [(r.line, r.name, r.qualifier, r.qtype, r.resolved) for r in fi.references]
        b = [(r.line, r.name, r.qualifier, r.qtype, r.resolved) for r in idx2.files[p].references]
        assert a == b
        assert fi.bases == idx2.files[p].bases and fi.aliases == idx2.files[p].aliases
        assert fi.attr_types == idx2.files[p].attr_types
    assert idx1.inherit_edges == idx2.inherit_edges
    assert one(idx2, "app.py", "speak", "self", "Service.go").resolved == "models.py::Dog.speak"


def test_cache_incremental_reresolves_when_target_changes(tmp_path, backend):
    root = tmp_path / "repo"
    shutil.copytree(FIX / "py", root)
    cp = str(tmp_path / "cache.sqlite")
    C.load_or_build(str(root), scan(str(root)), backend, cache_path=cp)
    # rename Dog.speak -> bark in models.py: app.py is unchanged (cache hit) but its ref must unresolve
    m = root / "models.py"
    m.write_text(m.read_text().replace("def speak(self):\n        return \"woof\"", "def bark(self):\n        return \"woof\""))
    idx, st = C.load_or_build(str(root), scan(str(root)), backend, cache_path=cp)
    assert st.misses == 1
    assert one(idx, "app.py", "speak", "self", "Service.go").resolved is None


def test_fixtures_leave_no_cache_dirs():
    assert not list(FIX.rglob(".ctxforge"))


def test_resolution_rate_on_fixtures(backend):
    """At least 80% of the *qualified* references that can name a repo symbol are decided."""
    total = decided = 0
    for lang in ("py", "ts", "go", "java"):
        idx = _build(lang, backend)
        bn = idx.symbols_by_name()
        for fi in idx.files.values():
            for r in fi.references:
                if r.qualifier and r.name in bn and not r.qonly:
                    total += 1
                    decided += bool(r.resolved)
    assert total >= 30
    assert decided / total >= 0.8, (decided, total)
