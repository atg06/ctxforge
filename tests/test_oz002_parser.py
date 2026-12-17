"""OZ-002: parser tests, run against both the tree-sitter and the regex back end."""
from pathlib import Path

import pytest

from ctxforge import parser
from ctxforge.models import SourceFile
from ctxforge.parser import build_index, parse_file, treesitter_available
from ctxforge.scanner import scan

ROOT = str(Path(__file__).parent / "fixtures" / "polyglot")

BACKENDS = [
    "regex",
    pytest.param("treesitter", marks=pytest.mark.skipif(not treesitter_available(),
                                                         reason="tree-sitter-language-pack not installed")),
]


@pytest.fixture(params=BACKENDS)
def backend(request):
    return request.param


@pytest.fixture
def idx(backend):
    return build_index(ROOT, scan(ROOT), backend=backend)


def sym(idx, path, qual):
    for s in idx.files[path].symbols:
        if s.qualname == qual:
            return s
    raise AssertionError(f"{qual} not in {path}: {[s.qualname for s in idx.files[path].symbols]}")


def mk(tmp_path, name, text, lang):
    p = tmp_path / name
    p.write_text(text)
    return SourceFile(path=name, abs_path=str(p), language=lang, size=len(text), mtime=0.0, sha1="x")


# ------------------------------------------------------------------ python
def test_py_line_ranges(idx):
    s = sym(idx, "pkg/models.py", "helper")
    assert (s.start_line, s.end_line) == (11, 16) and s.kind == "function"
    c = sym(idx, "pkg/models.py", "Base")
    assert (c.start_line, c.end_line) == (30, 47) and c.kind == "class"


def test_py_method_parent_and_kind(idx):
    m = sym(idx, "pkg/models.py", "Base.run")
    assert m.kind == "method" and m.parent == "pkg/models.py::Base" and m.id == "pkg/models.py::Base.run"
    assert sym(idx, "pkg/models.py", "Base.Inner.deep").parent == "pkg/models.py::Base.Inner"


def test_py_nested_function(idx):
    s = sym(idx, "pkg/models.py", "outer.inner")
    assert s.kind == "function" and s.parent == "pkg/models.py::outer"


def test_py_decorator_signature_and_range(idx):
    s = sym(idx, "pkg/models.py", "decorated")
    assert s.signature.startswith("@decorator\n@other.deco(1,")
    assert s.signature.endswith(') -> str:')
    assert s.start_line == 19  # first decorator line
    st = sym(idx, "pkg/models.py", "Base.make")
    assert st.signature == '@staticmethod\ndef make() -> "Base":'


def test_py_plain_signature_has_no_body(idx):
    assert sym(idx, "pkg/models.py", "helper").signature == "def helper(a: int, b: int = 2) -> int:"
    assert sym(idx, "pkg/models.py", "fetch_all").signature == "async def fetch_all(url):"


def test_py_docstrings(idx):
    assert sym(idx, "pkg/models.py", "helper").docstring == "Add two numbers.\n\nSecond line."
    assert sym(idx, "pkg/models.py", "Base").docstring == "Base class."
    assert sym(idx, "pkg/models.py", "decorated").docstring == "Decorated doc."
    assert sym(idx, "pkg/models.py", "Base.__init__").docstring is None


def test_py_duplicate_qualname_suffix(idx):
    quals = [s.qualname for s in idx.files["pkg/models.py"].symbols]
    assert "dup" in quals and "dup#2" in quals
    ids = [s.id for s in idx.files["pkg/models.py"].symbols]
    assert len(ids) == len(set(ids))


def test_py_module_consts_only_uppercase(idx):
    names = {s.name for s in idx.files["pkg/models.py"].symbols if s.kind == "const"}
    assert names == {"MAX_ITEMS", "DEFAULT_NAME"}


def test_py_imports_resolution(idx):
    res = {e.target: e.resolved_path for e in idx.files["pkg/sub/tools.py"].imports}
    assert res[".."] == "pkg/__init__.py"
    assert res["..models"] == "pkg/models.py"          # relative, parent package
    assert res[".extra"] == "pkg/sub/extra.py"          # relative, sibling (from . import extra)
    assert res["pkg.models"] == "pkg/models.py"         # absolute, repo-internal
    assert res["pkg.sub.extra"] == "pkg/sub/extra.py"
    assert res["requests"] is None


def test_py_external_imports_unresolved(idx):
    res = {e.target: e.resolved_path for e in idx.files["pkg/models.py"].imports}
    assert res == {"os": None, "json": None, "typing": None}


# ------------------------------------------------------------------ references
def test_reference_sources_python(idx):
    refs = idx.files["pkg/models.py"].references
    calls = {(r.src_symbol, r.name) for r in refs if r.kind == "call"}
    assert ("pkg/models.py::helper", "compute") in calls
    assert ("pkg/models.py::Base.run", "helper") in calls
    assert ("pkg/models.py::Base.run", "go_on") in calls          # attribute call -> last segment
    assert ("pkg/models.py::fetch_all", "get_data") in calls


def test_reference_noise_filtered(idx):
    names = {r.name for r in idx.files["pkg/models.py"].references}
    assert "self" not in names and "str" not in names and "return" not in names
    assert all(len(n) >= 2 for n in names)
    assert "helper" in names


def test_reference_does_not_include_definition_names(idx):
    refs = idx.files["pkg/sub/extra.py"].references
    assert not [r for r in refs if r.name == "thing"]


def test_reference_import_kind(idx):
    imp = {r.name for r in idx.files["pkg/sub/tools.py"].references if r.kind == "import"}
    assert {"helper", "Base", "thing"} <= imp


def test_reference_lines_inside_symbol(idx):
    fi = idx.files["pkg/models.py"]
    by_id = {s.id: s for s in fi.symbols}
    for r in fi.references:
        if r.src_symbol:
            s = by_id[r.src_symbol]
            assert s.start_line <= r.line <= s.end_line


# ------------------------------------------------------------------ typescript
def test_ts_symbols_and_kinds(idx):
    kinds = {s.qualname: s.kind for s in idx.files["web/app.ts"].symbols}
    assert kinds["greet"] == "function" and kinds["arrow"] == "function" and kinds["short"] == "function"
    assert kinds["LIMIT"] == "const" and kinds["Opts"] == "interface" and kinds["Id"] == "type"
    assert kinds["Color"] == "enum" and kinds["Widget"] == "class" and kinds["Outer"] == "module"
    assert kinds["Widget.render"] == "method" and kinds["Widget.create"] == "method"


def test_ts_signature_stops_before_brace(idx):
    assert sym(idx, "web/app.ts", "greet").signature == "export function greet(name: string): string"
    assert sym(idx, "web/app.ts", "Widget.render").signature == "render(ctx: Ctx): string"
    assert sym(idx, "web/app.ts", "Widget").signature == "export class Widget extends Base"
    assert sym(idx, "web/app.ts", "arrow").signature.endswith("Promise<void> =>")


def test_ts_ranges_and_method_parent(idx):
    g = sym(idx, "web/app.ts", "greet")
    assert (g.start_line, g.end_line) == (8, 10)
    w = sym(idx, "web/app.ts", "Widget")
    assert (w.start_line, w.end_line) == (32, 45)
    assert sym(idx, "web/app.ts", "Widget.render").parent == "web/app.ts::Widget"
    assert sym(idx, "web/app.ts", "Outer.inside").parent == "web/app.ts::Outer"


def test_ts_doc_comments(idx):
    assert sym(idx, "web/app.ts", "greet").docstring == "Greets a user."
    assert sym(idx, "web/app.ts", "Widget").docstring == "A widget."
    assert sym(idx, "web/app.ts", "Widget.render").docstring == "Render it."
    assert sym(idx, "web/app.ts", "arrow").docstring == "An arrow function"
    assert sym(idx, "web/app.ts", "plain").docstring is None


def test_ts_import_resolution(idx):
    res = {e.target: e.resolved_path for e in idx.files["web/app.ts"].imports}
    assert res["./lib/widget"] == "web/lib/widget.tsx"   # .tsx probing
    assert res["./lib"] == "web/lib/index.ts"            # directory index
    assert res["./types"] == "web/types.ts"
    assert res["./lib/legacy"] == "web/lib/legacy.js"    # require()
    assert res["path"] is None


def test_ts_references(idx):
    refs = {(r.src_symbol, r.name, r.kind) for r in idx.files["web/app.ts"].references}
    assert ("web/app.ts::greet", "render", "call") in refs
    assert ("web/app.ts::Widget.render", "helper", "call") in refs
    assert ("web/app.ts::Widget.create", "Widget", "call") in refs      # new Widget()


def test_js_function(idx):
    s = sym(idx, "web/lib/legacy.js", "old")
    assert (s.start_line, s.end_line, s.signature) == (1, 3, "function old(a, b)")


# ------------------------------------------------------------------ go
def test_go_symbols(idx):
    kinds = {s.qualname: s.kind for s in idx.files["svc/main.go"].symbols}
    assert kinds == {"Server": "struct", "Handler": "interface", "ID": "type", "Version": "const", "A": "const",
                     "B": "const", "Server.Start": "method", "main": "function"}


def test_go_method_parent_signature_doc(idx):
    m = sym(idx, "svc/main.go", "Server.Start")
    assert m.parent == "svc/main.go::Server"
    assert m.signature == "func (s *Server) Start(port int) error"
    assert m.docstring == "Start boots it."
    assert (m.start_line, m.end_line) == (29, 32)
    assert sym(idx, "svc/main.go", "Server").signature == "type Server struct"


def test_go_module_import_resolution(idx):
    res = {e.target: e.resolved_path for e in idx.files["svc/main.go"].imports}
    assert res["example.com/demo/svc/util"] == "svc/util/util.go"   # go.mod module prefix
    assert res["fmt"] is None and res["github.com/other/lib"] is None


# ------------------------------------------------------------------ rust
def test_rust_symbols(idx):
    kinds = {s.qualname: s.kind for s in idx.files["rs/src/lib.rs"].symbols}
    assert kinds["Point"] == "struct" and kinds["Shape"] == "enum" and kinds["Area"] == "interface"
    assert kinds["MAX"] == "const" and kinds["run"] == "function"
    assert kinds["Point.new"] == "method" and kinds["Point.area"] == "method" and kinds["Area.area"] == "method"


def test_rust_impl_method_parent_and_doc(idx):
    m = sym(idx, "rs/src/lib.rs", "Point.new")
    assert m.parent == "rs/src/lib.rs::Point" and m.docstring == "Make one."
    assert m.signature == "pub fn new(x: i32) -> Self"
    assert sym(idx, "rs/src/lib.rs", "Point").docstring == "A point."


def test_rust_mod_and_use_resolution(idx):
    res = {e.target: e.resolved_path for e in idx.files["rs/src/lib.rs"].imports}
    assert res["mod config"] == "rs/src/config.rs"
    assert res["mod net"] == "rs/src/net/mod.rs"
    assert res["crate::config::Settings"] == "rs/src/config.rs"
    assert res["crate::net::client::Client"] == "rs/src/net/client.rs"
    assert res["crate::net::server"] == "rs/src/net/server.rs"
    assert res["std::collections::HashMap"] is None
    sub = {e.target: e.resolved_path for e in idx.files["rs/src/net/mod.rs"].imports}
    assert sub["mod client"] == "rs/src/net/client.rs"


# ------------------------------------------------------------------ java
def test_java_symbols(idx):
    kinds = {s.qualname: s.kind for s in idx.files["java/com/acme/Main.java"].symbols}
    assert kinds == {"Main": "class", "Main.LIMIT": "const", "Main.run": "method", "Main.helper": "method",
                     "Main.Inner": "interface", "Main.Inner.act": "method", "Mode": "enum"}


def test_java_signature_doc_and_import(idx):
    m = sym(idx, "java/com/acme/Main.java", "Main.run")
    assert m.signature.endswith("public void run(int a, String b)") and m.docstring == "Runs."
    assert sym(idx, "java/com/acme/Main.java", "Main").docstring == "Entry point."
    res = {e.target: e.resolved_path for e in idx.files["java/com/acme/Main.java"].imports}
    assert res["com.acme.model.User"] == "java/com/acme/model/User.java"
    assert res["java.util.List"] is None


def test_java_references(idx):
    refs = {(r.src_symbol, r.name, r.kind) for r in idx.files["java/com/acme/Main.java"].references}
    assert ("java/com/acme/Main.java::Main.run", "helper", "call") in refs
    assert ("java/com/acme/Main.java::Main.run", "User", "call") in refs  # new User()


# ------------------------------------------------------------------ robustness / misc
def test_broken_file_does_not_crash(idx):
    names = [s.name for s in idx.files["pkg/broken.py"].symbols]
    assert "good" in names


@pytest.mark.parametrize("lang,name", [("python", "x.py"), ("typescript", "x.ts"), ("go", "x.go"),
                                       ("rust", "x.rs"), ("java", "x.java"), ("javascript", "x.js")])
def test_garbage_and_truncated_inputs(tmp_path, backend, lang, name):
    texts = ["", "\x00\x01\x02 {{{{ ((( \"\"\" ' `", "def (((", "class {", "func (", "fn {{{ impl <", "}}}}",
             "/* unterminated", "\"unterminated", "x" * 5000, "(" * 3000]
    for t in texts:
        fi = parse_file(mk(tmp_path, name, t, lang), backend=backend)
        for s in fi.symbols:
            assert 1 <= s.start_line <= s.end_line


def test_unsupported_language_gives_empty_index(tmp_path):
    fi = parse_file(mk(tmp_path, "a.lua", "function foo() end\n", "lua"))   # OZ-016: ruby is supported now
    assert fi.symbols == [] and fi.references == [] and fi.imports == []


def test_env_forces_regex_backend(monkeypatch, tmp_path):
    monkeypatch.setenv("CTXFORGE_BACKEND", "regex")
    assert parser._pick_backend("python", None) == "regex"
    fi = parse_file(mk(tmp_path, "a.py", "def foo():\n    return 1\n", "python"))
    assert [s.name for s in fi.symbols] == ["foo"]


def test_env_forces_treesitter(monkeypatch):
    if not treesitter_available():
        pytest.skip("no tree-sitter")
    monkeypatch.setenv("CTXFORGE_BACKEND", "treesitter")
    assert parser._pick_backend("go", None) == "treesitter"
    assert parser._pick_backend("lua", None) == "regex"   # unsupported language falls back


def test_backends_agree_on_symbols():
    if not treesitter_available():
        pytest.skip("no tree-sitter")
    files = scan(ROOT)
    a = build_index(ROOT, files, backend="regex")
    b = build_index(ROOT, files, backend="treesitter")
    for p in a.files:
        sa = [(s.id, s.kind, s.start_line, s.end_line, s.parent) for s in a.files[p].symbols]
        sb = [(s.id, s.kind, s.start_line, s.end_line, s.parent) for s in b.files[p].symbols]
        assert sa == sb, p


def test_build_index_minirepo_and_determinism(minirepo):
    files = scan(minirepo)
    i1 = build_index(minirepo, files)
    i2 = build_index(minirepo, files)
    assert [s.id for s in i1.all_symbols()] == [s.id for s in i2.all_symbols()]
    names = {s.name for s in i1.all_symbols()}
    assert {"add", "Calc", "mul", "greet", "Run"} <= names
    assert "Calc.mul" in {s.qualname for s in i1.all_symbols()}
