"""OZ-016: C#, PHP, Kotlin, Swift, C, C++ and Ruby -- symbols, parents, line ranges, docs, imports.

Every test that looks at one back end is parametrised over ``regex`` and ``treesitter``; the agreement tests
compare the two directly (symbol ids, kinds, line ranges and parents must be identical).

Documented regex-only limits (the fixtures and snippets avoid them): a second declaration on the same line as
an earlier one (``var a: Int; func f() {}``) and Ruby heredocs.  Both are covered by the tree-sitter back end.
"""
from pathlib import Path

import pytest

from ctxforge.models import SourceFile
from ctxforge.parser import SUPPORTED_LANGUAGES, build_index, parse_file, treesitter_available
from ctxforge.scanner import LANGUAGES, detect_language, scan

ROOT = str(Path(__file__).parent / "fixtures" / "polyglot2")

BACKENDS = [
    "regex",
    pytest.param("treesitter", marks=pytest.mark.skipif(not treesitter_available(),
                                                         reason="tree-sitter-language-pack not installed")),
]
NEW_LANGS = ("csharp", "php", "kotlin", "swift", "c", "cpp", "ruby")


@pytest.fixture(params=BACKENDS)
def backend(request):
    return request.param


@pytest.fixture(scope="module")
def files():
    return scan(ROOT)


@pytest.fixture
def idx(backend, files):
    return build_index(ROOT, files, backend=backend)


def sym(idx, path, qual):
    for s in idx.files[path].symbols:
        if s.qualname == qual:
            return s
    raise AssertionError(f"{qual} not in {path}: {[s.qualname for s in idx.files[path].symbols]}")


def lines(idx, path, qual):
    s = sym(idx, path, qual)
    return (s.start_line, s.end_line)


def imports(idx, path):
    return [(e.target, e.resolved_path) for e in idx.files[path].imports]


def mk(tmp_path, name, text, lang):
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text.encode("utf-8"))  # exact bytes: no platform newline/encoding changes
    return SourceFile(path=name, abs_path=str(p), language=lang, size=len(text), mtime=0.0, sha1="x")


# ------------------------------------------------------------------ scanner
@pytest.mark.parametrize("name,lang", [
    ("A.cs", "csharp"), ("a.php", "php"), ("a.kt", "kotlin"), ("build.gradle.kts", "kotlin"), ("a.swift", "swift"),
    ("a.c", "c"), ("a.cpp", "cpp"), ("a.cc", "cpp"), ("a.cxx", "cpp"), ("a.hpp", "cpp"), ("a.hh", "cpp"),
    ("a.rb", "ruby"), ("a.h", "c"),
])
def test_scanner_detects_new_extensions(name, lang):
    assert detect_language(name) == lang
    assert all(l in SUPPORTED_LANGUAGES for l in NEW_LANGS)
    assert LANGUAGES[Path(name).suffix] == lang or name.endswith(".h")


def test_scanner_h_heuristic():
    assert detect_language("x.h", b"int add(int a, int b);\n#define N 3\n") == "c"
    assert detect_language("x.h", b"#ifdef __cplusplus\nextern \"C\" {\n#endif\nint f(void);\n") == "c"
    assert detect_language("x.h", b"/* this class is documented */\nint f(void);\n") == "c"
    assert detect_language("x.h", b"namespace a { int f(); }\n") == "cpp"
    assert detect_language("x.h", b"class Foo {\npublic:\n  Foo();\n};\n") == "cpp"
    assert detect_language("x.h", b"template <typename T> T id(T x);\n") == "cpp"
    assert detect_language("x.h", b"#include <vector>\nint f();\n") == "cpp"
    assert detect_language("x.h", b"struct S { virtual void f(); };\n") == "cpp"


def test_scan_applies_h_heuristic(make_repo):
    root = make_repo({"c.h": "int f(int);\n", "p.h": "namespace n { void g(); }\n", "q.cs": "class Q {}\n"})
    langs = {f.path: f.language for f in scan(root)}
    assert langs == {"c.h": "c", "p.h": "cpp", "q.cs": "csharp"}


# ------------------------------------------------------------------ c#
def test_cs_namespace_class_and_parents(idx):
    p = "cs/Services/UserService.cs"
    ns = sym(idx, p, "Acme.Services")
    assert ns.kind == "module" and (ns.start_line, ns.end_line) == (5, 51) and ns.parent is None
    c = sym(idx, p, "Acme.Services.UserService")
    assert c.kind == "class" and (c.start_line, c.end_line) == (16, 41) and c.parent == f"{p}::Acme.Services"
    m = sym(idx, p, "Acme.Services.UserService.Save")
    assert m.kind == "method" and m.parent == c.id and m.id == f"{p}::Acme.Services.UserService.Save"
    assert lines(idx, p, "Acme.Services.UserService.Save") == (26, 30)


def test_cs_kinds(idx):
    p = "cs/Services/UserService.cs"
    assert sym(idx, p, "Acme.Services.IUserService").kind == "interface"
    assert sym(idx, p, "Acme.Services.UserService.Stats").kind == "struct"
    assert sym(idx, p, "Acme.Services.Person").kind == "class"        # record
    assert sym(idx, p, "Acme.Services.Handler").kind == "type"        # delegate
    assert sym(idx, p, "Acme.Services.IUserService.Find").kind == "method"
    assert lines(idx, p, "Acme.Services.IUserService.Find") == (9, 9)  # bodiless interface member
    assert sym(idx, p, "Acme.Services.UserService.Pick").signature == \
        "public static T Pick<T>(IEnumerable<T> items) where T : class"


def test_cs_file_scoped_namespace_attrs_const_and_xml_doc(idx):
    p = "cs/Models/User.cs"
    assert lines(idx, p, "Acme.Models") == (3, 39)                    # file-scoped: to the end of the file
    u = sym(idx, p, "Acme.Models.User")
    assert (u.start_line, u.end_line) == (8, 33)                      # [Serializable] belongs to the symbol
    assert u.signature == "[Serializable]\npublic class User" and u.docstring == "A user of the system."
    assert sym(idx, p, "Acme.Models.User.MaxNameLength").kind == "const"
    assert sym(idx, p, "Acme.Models.User.Anonymous").kind == "const"  # static readonly
    assert sym(idx, p, "Acme.Models.User.Label").docstring == "Returns a display label.\nThe label."
    assert lines(idx, p, "Acme.Models.User.Label") == (25, 25)        # expression-bodied
    assert sym(idx, p, "Acme.Models.User.User").kind == "method"      # constructor
    assert sym(idx, p, "Acme.Models.User.~User").kind == "method"     # finalizer
    assert sym(idx, p, "Acme.Models.Role").kind == "enum"


def test_cs_properties_and_plain_fields_are_not_symbols(idx):
    names = {s.name for s in idx.files["cs/Models/User.cs"].symbols}
    assert "Id" not in names and "Name" not in names


def test_cs_comment_doc_and_using_resolution(idx):
    p = "cs/Services/UserService.cs"
    assert sym(idx, p, "Acme.Services.UserService.Find").docstring == "Looks a user up by name."
    assert imports(idx, p) == [("System", None), ("System.Collections.Generic", None),
                               ("Acme.Models", "cs/Models/User.cs")]


def test_cs_references(idx):
    refs = idx.files["cs/Services/UserService.cs"].references
    save = "cs/Services/UserService.cs::Acme.Services.UserService.Save"
    assert any(r.name == "Log" and r.kind == "call" and r.src_symbol == save for r in refs)
    assert any(r.name == "Label" and r.kind == "call" for r in refs)
    assert any(r.name == "Models" and r.kind == "import" for r in refs)


# ------------------------------------------------------------------ php
def test_php_class_methods_and_docs(idx):
    p = "php/src/Models/User.php"
    c = sym(idx, p, "User")
    assert c.kind == "class" and (c.start_line, c.end_line) == (12, 35) and c.docstring == "A user."
    m = sym(idx, p, "User.fullName")
    assert m.kind == "method" and m.parent == c.id and (m.start_line, m.end_line) == (21, 24)
    assert m.docstring == "Full name." and m.signature == "public function fullName(): string"
    assert sym(idx, p, "User.make").signature == "public static function make(string $first, string $last): static"
    assert sym(idx, p, "User.ROLE_ADMIN").kind == "const"
    assert lines(idx, p, "User.__construct") == (16, 18)             # multi-line promoted constructor


def test_php_trait_interface_enum_function_const(idx):
    g = "php/src/Util/Greeter.php"
    assert sym(idx, g, "Loggable").kind == "module"                  # trait
    assert sym(idx, g, "Loggable.log").parent == f"{g}::Loggable"
    assert sym(idx, g, "Greets").kind == "interface"
    assert sym(idx, g, "Tone").kind == "enum" and sym(idx, g, "Tone.label").kind == "method"
    assert sym(idx, g, "Greeter").signature == "final class Greeter"
    h = "php/src/helpers.php"
    f = sym(idx, h, "format_name")
    assert f.kind == "function" and f.parent is None and f.docstring == "Formats a name."
    assert sym(idx, h, "APP_VERSION").kind == "const"


def test_php_use_and_require_resolution(idx):
    assert imports(idx, "php/src/Models/User.php") == [
        ("App\\Util\\Greeter", "php/src/Util/Greeter.php"),
        ("App\\Contracts\\Jsonable", "php/src/Contracts/Jsonable.php"),   # group use expanded
        ("App\\Contracts\\Comparable", None),                              # no such file: unresolved
        ("__DIR__/../helpers.php", "php/src/helpers.php"),
    ]


def test_php_references(idx):
    refs = idx.files["php/src/Models/User.php"].references
    assert any(r.name == "format_name" and r.kind == "call" and r.src_symbol.endswith("User.fullName") for r in refs)
    assert any(r.name == "hello" and r.kind == "call" for r in refs)
    assert not any(r.name.startswith("$") for r in refs)


def test_php_braced_namespace_and_unbraced(tmp_path, backend):
    fi = parse_file(mk(tmp_path, "a.php", "<?php\nnamespace A\\B {\n    class K {\n        public function m() {}\n"
                                          "    }\n    function f() {}\n}\n", "php"), backend=backend)
    got = {s.qualname: (s.kind, s.parent) for s in fi.symbols}
    assert got["A\\B"] == ("module", None) and got["A\\B.K"][0] == "class"
    assert got["A\\B.K.m"][0] == "method" and got["A\\B.f"][0] == "function"
    fi = parse_file(mk(tmp_path, "b.php", "<?php\nnamespace A\\B;\nclass K {}\n", "php"), backend=backend)
    assert [s.qualname for s in fi.symbols] == ["K"]                 # `namespace X;` creates no symbol


# ------------------------------------------------------------------ kotlin
def test_kt_classes_companion_and_members(idx):
    p = "kt/com/acme/model/User.kt"
    u = sym(idx, p, "User")
    assert u.kind == "class" and (u.start_line, u.end_line) == (6, 14) and u.docstring == "A user of the system."
    assert u.signature == "data class User(val id: Int, val name: String)"
    comp = sym(idx, p, "User.Companion")
    assert comp.kind == "class" and comp.parent == u.id and (comp.start_line, comp.end_line) == (9, 13)
    assert sym(idx, p, "User.Companion.MAX_NAME").kind == "const"
    assert sym(idx, p, "User.Companion.anonymous").kind == "method"
    assert sym(idx, p, "User.label").signature == "fun label(): String"      # expression body not in signature
    assert sym(idx, p, "Role").kind == "enum" and lines(idx, p, "Role") == (16, 16)
    assert sym(idx, p, "UserList").kind == "type"


def test_kt_interface_object_nested_and_top_level(idx):
    p = "kt/com/acme/service/UserService.kt"
    assert sym(idx, p, "UserRepo").kind == "interface"
    assert lines(idx, p, "UserRepo.find") == (10, 10) and sym(idx, p, "UserRepo.find").kind == "method"
    assert sym(idx, p, "UserService.Cache.clear").parent == f"{p}::UserService.Cache"
    assert sym(idx, p, "Registry").kind == "class"                           # object
    ext = sym(idx, p, "shout")
    assert ext.kind == "function" and ext.signature == "fun String.shout(): String"   # extension fun
    assert sym(idx, p, "topLevel").kind == "function" and lines(idx, p, "topLevel") == (38, 40)
    assert sym(idx, p, "DEFAULT_LIMIT").kind == "const"
    assert sym(idx, p, "UserService.find").docstring == "Finds a user."


def test_kt_import_resolution(idx):
    assert imports(idx, "kt/com/acme/service/UserService.kt") == [
        ("com.acme.model.User", "kt/com/acme/model/User.kt"),
        ("com.acme.model.Role", "kt/com/acme/model/User.kt"),    # alias; declared in User.kt (type lookup)
        ("com.acme.util.*", "kt/com/acme/util/Strings.kt"),      # wildcard -> package directory
    ]


# ------------------------------------------------------------------ swift
def test_swift_types_members_and_docs(idx):
    p = "swift/Sources/App/Models/User.swift"
    u = sym(idx, p, "User")
    assert u.kind == "struct" and (u.start_line, u.end_line) == (6, 19) and u.docstring == "A user of the system."
    assert sym(idx, p, "User.init").kind == "method" and lines(idx, p, "User.init") == (10, 13)
    assert sym(idx, p, "User.label").docstring == "Display label."
    assert sym(idx, p, "UserRepo").kind == "interface" and sym(idx, p, "UserRepo.find").kind == "method"
    assert sym(idx, p, "Role").kind == "enum" and sym(idx, p, "Role.isAdmin").parent == f"{p}::Role"
    assert sym(idx, p, "maxNameLength").kind == "const" and sym(idx, p, "UserList").kind == "type"


def test_swift_extension_actor_and_functions(idx):
    p = "swift/Sources/App/Service.swift"
    assert sym(idx, p, "UserService").signature == "class UserService: UserRepo"
    assert sym(idx, p, "UserService.make").signature == "static func make() -> UserService"
    assert sym(idx, p, "UserService.deinit").kind == "method"
    ext = sym(idx, p, "User.shout")                      # `extension User` adds no symbol of its own
    assert ext.kind == "method" and ext.parent is None and lines(idx, p, "User.shout") == (17, 19)
    assert sym(idx, p, "Counter").kind == "class" and sym(idx, p, "Counter.inc").parent == f"{p}::Counter"
    assert sym(idx, p, "topLevel").kind == "function"


def test_swift_extension_links_parent_in_same_file(tmp_path, backend):
    fi = parse_file(mk(tmp_path, "a.swift", "struct S {\n    var a = 1\n}\n\nextension S {\n    func f() {}\n}\n",
                       "swift"), backend=backend)
    got = {s.qualname: s.parent for s in fi.symbols}
    assert got == {"S": None, "S.f": "a.swift::S"}


def test_swift_module_import_resolution(idx):
    assert imports(idx, "swift/Sources/App/Service.swift") == [
        ("Foundation", None), ("Models", "swift/Sources/App/Models/User.swift")]


# ------------------------------------------------------------------ c
def test_c_macros_typedef_struct_enum(idx):
    h, c = "c/include/util.h", "c/src/util.c"
    assert sym(idx, h, "MAX_N").kind == "const" and sym(idx, h, "MAX_N").signature == "#define MAX_N 10"
    assert sym(idx, h, "SQUARE").kind == "function"                          # function-like macro
    p = sym(idx, h, "Point")
    assert p.kind == "struct" and (p.start_line, p.end_line) == (7, 10)
    assert p.signature == "typedef struct { ... } Point"
    assert "UTIL_H" not in {s.name for s in idx.files[h].symbols}           # include guard has no value
    assert sym(idx, c, "Node").kind == "struct" and lines(idx, c, "Node") == (4, 7)
    assert sym(idx, c, "Color").kind == "enum" and sym(idx, c, "myint").kind == "type"
    assert sym(idx, c, "LIMIT").kind == "const"


def test_c_functions_docs_and_header_prototypes(idx):
    c, h = "c/src/util.c", "c/include/util.h"
    add = sym(idx, c, "add")
    assert add.kind == "function" and (add.start_line, add.end_line) == (18, 21)
    assert add.docstring == "Adds two numbers." and add.signature == "int add(int a, int b)"
    assert sym(idx, c, "helper2").signature == "static void helper2(void)"
    assert sym(idx, h, "add").kind == "function" and lines(idx, h, "add") == (12, 12)   # prototype in a header
    assert "int proto" not in str([s.signature for s in idx.files[c].symbols])


def test_c_include_resolution_and_calls(idx):
    assert imports(idx, "c/src/util.c") == [("<stdio.h>", None), ("util.h", "c/include/util.h")]
    assert imports(idx, "c/src/main.c") == [("../include/util.h", "c/include/util.h")]
    refs = idx.files["c/src/main.c"].references
    assert any(r.name == "add" and r.kind == "call" and r.src_symbol == "c/src/main.c::main" for r in refs)
    assert any(r.name == "SQUARE" and r.kind == "call" for r in refs)


# ------------------------------------------------------------------ c++
def test_cpp_namespace_class_members(idx):
    p = "cpp/include/shape.hpp"
    ns = sym(idx, p, "geo")
    assert ns.kind == "module" and (ns.start_line, ns.end_line) == (4, 28)
    c = sym(idx, p, "geo.Shape")
    assert c.kind == "class" and c.parent == ns.id and (c.start_line, c.end_line) == (7, 18)
    assert c.signature == "template <typename T>\nclass Shape" and c.docstring == "Base shape."
    for q in ("geo.Shape.Shape", "geo.Shape.~Shape", "geo.Shape.area", "geo.Shape.id", "geo.Shape.operator=="):
        assert sym(idx, p, q).kind == "method" and sym(idx, p, q).parent == c.id
    assert sym(idx, p, "geo.Shape.area").signature == "virtual double area() const = 0"
    assert lines(idx, p, "geo.Shape.id") == (13, 13)


def test_cpp_struct_enum_class_using_constexpr(idx):
    p = "cpp/include/shape.hpp"
    assert sym(idx, p, "geo.Point").kind == "struct"
    k = sym(idx, p, "geo.Kind")
    assert k.kind == "enum" and k.signature == "enum class Kind"
    assert sym(idx, p, "geo.Points").kind == "type" and sym(idx, p, "geo.PI").kind == "const"
    assert "id_" not in {s.name for s in idx.files[p].symbols}               # data members are not symbols


def test_cpp_out_of_line_methods(idx):
    p = "cpp/src/circle.cpp"
    assert lines(idx, p, "Circle") == (4, 10)
    assert sym(idx, p, "Circle.area").parent == f"{p}::Circle" and lines(idx, p, "Circle.area") == (6, 6)
    out = sym(idx, p, "Circle.area#2")                       # `double Circle::area() const {...}`
    assert out.kind == "method" and out.parent == f"{p}::Circle" and out.signature == "double Circle::area() const"
    foo = sym(idx, p, "Foo.bar")                             # Foo is declared elsewhere: qualname only
    assert foo.kind == "method" and foo.parent is None
    assert sym(idx, p, "main").kind == "function"


def test_cpp_include_resolution(idx):
    assert imports(idx, "cpp/src/circle.cpp") == [("shape.hpp", "cpp/include/shape.hpp"),
                                                  ("../include/shape.hpp", "cpp/include/shape.hpp")]
    assert imports(idx, "cpp/include/shape.hpp") == [("<vector>", None)]
    refs = idx.files["cpp/src/circle.cpp"].references
    assert any(r.name == "grow" and r.kind == "call" and r.src_symbol.endswith("Foo.bar") for r in refs)


# ------------------------------------------------------------------ ruby
def test_rb_modules_classes_methods(idx):
    p = "rb/lib/acme/user.rb"
    m = sym(idx, p, "Acme")
    assert m.kind == "module" and (m.start_line, m.end_line) == (2, 23) and m.docstring == "A user."
    u = sym(idx, p, "Acme.User")
    assert u.kind == "class" and u.parent == m.id and (u.start_line, u.end_line) == (3, 22)
    assert sym(idx, p, "Acme.User.MAX").kind == "const"
    assert lines(idx, p, "Acme.User.initialize") == (6, 8) and sym(idx, p, "Acme.User.initialize").kind == "method"
    b = sym(idx, p, "Acme.User.build")
    assert b.signature == "def self.build(name)" and b.docstring == "Builds a user." and b.kind == "method"
    assert sym(idx, p, "Acme.User.meta").parent == u.id      # `class << self` is transparent
    assert lines(idx, p, "Acme.User.meta") == (20, 20)       # one-line `def meta; end`


def test_rb_top_level_def_and_comment_inside_module(idx):
    p = "rb/lib/acme/service.rb"
    assert sym(idx, p, "top").kind == "function" and sym(idx, p, "top").parent is None
    s = sym(idx, p, "Acme.Service")
    assert s.signature == "class Service < Base" and s.docstring == "Finds users."
    assert lines(idx, p, "Acme.Service.find") == (6, 8)


def test_rb_require_resolution(idx):
    assert imports(idx, "rb/lib/acme.rb") == [("json", None), ("./acme/user", "rb/lib/acme/user.rb"),
                                              ("acme/service", "rb/lib/acme/service.rb")]
    assert imports(idx, "rb/lib/acme/service.rb") == [("./user", "rb/lib/acme/user.rb")]
    refs = idx.files["rb/lib/acme/service.rb"].references
    assert any(r.name == "build" and r.kind == "call" and r.src_symbol.endswith("Service.helper") for r in refs)


# ------------------------------------------------------------------ both back ends agree
def _shape(fi):
    return [(s.id, s.kind, s.start_line, s.end_line, s.parent) for s in fi.symbols]


@pytest.mark.skipif(not treesitter_available(), reason="tree-sitter-language-pack not installed")
def test_backends_agree_on_fixture_symbols(files):
    a = build_index(ROOT, files, backend="regex")
    b = build_index(ROOT, files, backend="treesitter")
    assert sorted(a.files) == sorted(b.files) and len(a.files) >= 19
    for p in a.files:
        assert _shape(a.files[p]) == _shape(b.files[p]), p
        assert [(s.signature, s.docstring) for s in a.files[p].symbols] == \
            [(s.signature, s.docstring) for s in b.files[p].symbols], p
        assert [(e.target, e.resolved_path) for e in a.files[p].imports] == \
            [(e.target, e.resolved_path) for e in b.files[p].imports], p


SNIPPETS = {
    "csharp": ("a.cs", """using System;
namespace A.B {
    public abstract class Base<T> : IFoo<T> where T : class
    {
        [Obsolete("x")]
        public abstract void Run(int a);
        protected internal virtual async Task<List<int>> LoadAsync(string s, CancellationToken ct = default) {
            return await Foo(s);
        }
        public int Count => _items.Count;
        public int Twice(int x) => x * 2;
        public static Base<T> operator +(Base<T> a, Base<T> b) { return a; }
        public event EventHandler Changed;
        private const string K = "a;b{";
        public static readonly int[] Arr = new int[] { 1, 2 };
        public Dictionary<string, List<int>> Map() { return null; }
        public (int, int) Pair() { return (1, 2); }
        enum E { A, B }
        public class Nested { public void M() {} }
    }
    public readonly record struct V(int A);
    public sealed record Pt(int X, int Y) { public int Sum() => X + Y; }
    interface IFoo<T> { T Get(); }
}
"""),
    "php": ("a.php", """<?php
namespace App;
use Foo\\Bar;
#[Attribute]
abstract class Base extends Other implements A, B
{
    use T1, T2;
    public const X = 1, Y = 2;
    protected array $items = [];
    public function __construct(
        private string $a,
        protected int $b = 5,
    ) {
    }
    #[Route('/x')]
    abstract public function area(): float;
    final public static function make(): static { return new static(1); }
    private function helper($cb = function() { return 1; }) { $f = fn($x) => $x; }
}
function top(int ...$xs): int { return array_sum($xs); }
if (!function_exists('guard')) {
    function guard() {}
}
enum Level: int
{
    case Low = 1;
    public static function fromLabel(string $l): self { return self::Low; }
}
trait Counts { public function inc(): void { $this->n++; } }
"""),
    "kotlin": ("a.kt", """package a.b
import a.c.D
@Suppress("x")
sealed class Result<out T> {
    data class Ok<T>(val v: T) : Result<T>()
    object Nope : Result<Nothing>()
}
abstract class Base(
    val a: Int,
    val b: String = "x",
) : Parent(a), Iface by impl {
    abstract fun run()
    open suspend fun load(id: Long): List<Int> = withContext(IO) {
        listOf(1)
    }
    fun <T : Comparable<T>> max(a: T, b: T): T =
        if (a > b) a else b
    var prop: Int = 0
        get() = field
    companion object Factory {
        const val TAG = "t"
        @JvmStatic fun make(): Base = TODO()
    }
    constructor(x: Int) : this(x, "y")
}
fun interface Handler { fun handle(e: Event) }
typealias Cb = (Int) -> Unit
private const val MAX_SIZE = 100
val notConst = 5
fun Int.times2(): Int {
    fun local() {}
    return this * 2
}
"""),
    "swift": ("a.swift", """import UIKit
public final class VC: UIViewController, UITableViewDelegate {
    @IBOutlet weak var table: UITableView!
    @objc func tap(_ sender: Any) {}
    public init?(coder: NSCoder) { super.init(coder: coder) }
    convenience init() { self.init(coder: NSCoder())! }
    func generic<T: Equatable>(_ a: T, b: [T]) throws -> Int where T: Hashable {
        return 1
    }
    var computed: Int { return 1 }
    class func make() -> VC { VC() }
    deinit { }
    enum Inner: String { case a = "a" }
}
extension Array where Element == Int {
    func total() -> Int { reduce(0, +) }
}
protocol Shape: AnyObject {
    var area: Double { get }
    func draw()
    mutating func scale(by: Double)
}
indirect enum Tree { case leaf, node(Tree, Tree) }
@available(iOS 13, *)
public func fetch(url: URL) async throws -> Data { Data() }
let globalConst = 5
var globalVar = 6
"""),
    "c": ("a.c", """#include <stdio.h>
#define VERSION "1.0"
#define MAX(a, b) \\
    ((a) > (b) ? (a) : (b))
#define EMPTY
typedef unsigned long ulong_t;
typedef void (*callback_t)(int, void *);
typedef struct node {
    int v;
    struct node *next;
} node_t;
typedef enum { A, B } kind_t;
union Bits { int i; float f; };
struct point { int x, y; };
struct point origin = {0, 0};
static const char *names[] = {"a", "b"};
const int TABLE[3] = {1, 2, 3};
int arr[10];
static inline int sq(int x) { return x * x; }
struct point *make_point(int x, int y)
{
    return malloc(sizeof(struct point));
}
char *
dup_str(const char *s)
{
    return strdup(s);
}
int main(void) {
    if (1) { return 0; }
}
"""),
    "cpp": ("a.hpp", """#pragma once
#include <string>
namespace a { namespace b {
class Foo : public Bar<int>, private Baz {
public:
    explicit Foo(int x) : x_(x), y_{0} {}
    Foo(const Foo&) = default;
    ~Foo();
    Foo& operator=(const Foo& o) { x_ = o.x_; return *this; }
    int operator()(int a) const { return a; }
    operator bool() const { return true; }
    template <typename T> T get() const { return T(); }
    virtual void run() = 0;
    int x_ = 0;
    using Ptr = std::shared_ptr<Foo>;
    struct Inner { int a; };
signals:
    void changed();
};
template <typename T, int N = 3>
struct Arr { T data[N]; T& at(int i) { return data[i]; } };
inline int add(int a, int b) { return a + b; }
int sub(int a, int b);
}}
namespace { int hidden() { return 1; } }
Foo Foo::create() { return Foo(1); }
Foo::~Foo() {}
extern "C" void c_api(int);
"""),
    "ruby": ("a.rb", """require "set"
module Outer
  module Inner
    class Deep < Struct.new(:a)
      DEFAULT = { a: 1 }.freeze
      LIST = [
        1,
        2,
      ].freeze
      attr_reader :a
      def initialize(a) = @a = a
      def self.build(*args, **opts, &blk)
        new(*args)
      end
      def ==(other)
        a == other.a
      end
      def valid?
        !a.nil?
      end
      def save!; true; end
      private
      private def inline_private
        2
      end
      class << self
        def create
          new
        end
      end
      [:a, :b].each do |n|
        def inside_block; end
      end
      if ENV["X"]
        def cond; end
      end
    end
  end
  class Outer::Other; end
end
class Foo::Bar < Baz
  FOO = 1
  X ||= 3
end
def helper(x, y = 2)
  puts "x#{x} # not a comment"
end
"""),
}

# the exact symbol list (qualname:kind) both back ends must produce for each snippet
EXPECTED = {
    "csharp": (
        "A.B:module", "A.B.Base:class", "A.B.Base.Run:method", "A.B.Base.LoadAsync:method",
        "A.B.Base.Twice:method", "A.B.Base.K:const", "A.B.Base.Arr:const", "A.B.Base.Map:method",
        "A.B.Base.Pair:method", "A.B.Base.E:enum", "A.B.Base.Nested:class", "A.B.Base.Nested.M:method",
        "A.B.V:struct", "A.B.Pt:class", "A.B.Pt.Sum:method", "A.B.IFoo:interface", "A.B.IFoo.Get:method",
    ),
    "php": (
        "Base:class", "Base.X:const", "Base.Y:const", "Base.__construct:method", "Base.area:method",
        "Base.make:method", "Base.helper:method", "top:function", "Level:enum", "Level.fromLabel:method",
        "Counts:module", "Counts.inc:method",
    ),
    "kotlin": (
        "Result:class", "Result.Ok:class", "Result.Nope:class", "Base:class", "Base.run:method",
        "Base.load:method", "Base.max:method", "Base.Factory:class", "Base.Factory.TAG:const",
        "Base.Factory.make:method", "Handler:interface", "Handler.handle:method", "Cb:type", "MAX_SIZE:const",
        "times2:function",
    ),
    "swift": (
        "VC:class", "VC.tap:method", "VC.init:method", "VC.init#2:method", "VC.generic:method",
        "VC.make:method", "VC.deinit:method", "VC.Inner:enum", "Array.total:method", "Shape:interface",
        "Shape.draw:method", "Shape.scale:method", "Tree:enum", "fetch:function", "globalConst:const",
    ),
    "c": (
        "VERSION:const", "MAX:function", "ulong_t:type", "callback_t:type", "node:struct", "kind_t:enum",
        "Bits:struct", "point:struct", "names:const", "TABLE:const", "sq:function", "make_point:function",
        "dup_str:function", "main:function",
    ),
    "cpp": (
        "a:module", "a.b:module", "a.b.Foo:class", "a.b.Foo.Foo:method", "a.b.Foo.Foo#2:method",
        "a.b.Foo.~Foo:method", "a.b.Foo.operator=:method", "a.b.Foo.operator():method", "a.b.Foo.get:method",
        "a.b.Foo.run:method", "a.b.Foo.Ptr:type", "a.b.Foo.Inner:struct", "a.b.Foo.changed:method",
        "a.b.Arr:struct", "a.b.Arr.at:method", "a.b.add:function", "a.b.sub:function", "hidden:function",
        "Foo.create:method", "Foo.~Foo:method", "c_api:function",
    ),
    "ruby": (
        "Outer:module", "Outer.Inner:module", "Outer.Inner.Deep:class", "Outer.Inner.Deep.DEFAULT:const",
        "Outer.Inner.Deep.LIST:const", "Outer.Inner.Deep.initialize:method", "Outer.Inner.Deep.build:method",
        "Outer.Inner.Deep.==:method", "Outer.Inner.Deep.valid?:method", "Outer.Inner.Deep.save!:method",
        "Outer.Inner.Deep.inline_private:method", "Outer.Inner.Deep.create:method", "Outer.Outer::Other:class",
        "Foo::Bar:class", "Foo::Bar.FOO:const", "helper:function",
    ),
}


@pytest.mark.parametrize("lang", NEW_LANGS)
def test_snippet_symbols(tmp_path, backend, lang):
    name, text = SNIPPETS[lang]
    fi = parse_file(mk(tmp_path, name, text, lang), backend=backend)
    assert [f"{s.qualname}:{s.kind}" for s in fi.symbols] == list(EXPECTED[lang])
    ids = [s.id for s in fi.symbols]
    assert len(ids) == len(set(ids))                                   # ids stay unique
    for s in fi.symbols:
        assert 1 <= s.start_line <= s.end_line
        if s.parent:
            assert s.parent in ids


@pytest.mark.skipif(not treesitter_available(), reason="tree-sitter-language-pack not installed")
@pytest.mark.parametrize("lang", NEW_LANGS)
def test_backends_agree_on_edge_snippets(tmp_path, lang):
    name, text = SNIPPETS[lang]
    sf = mk(tmp_path, name, text, lang)
    assert _shape(parse_file(sf, backend="regex")) == _shape(parse_file(sf, backend="treesitter"))


@pytest.mark.parametrize("lang", NEW_LANGS)
def test_same_line_class_bodies(tmp_path, backend, lang):
    """`class A { member }` on one line still yields the member (both back ends)."""
    one = {
        "csharp": ("a.cs", "namespace N;\npublic class A { public void M() {} }\n", {"N", "N.A", "N.A.M"}),
        "php": ("a.php", "<?php\nclass K { public function m() {} }\n", {"K", "K.m"}),
        "kotlin": ("a.kt", "class A { fun f() {} }\n", {"A", "A.f"}),
        "swift": ("a.swift", "class C { init() {} }\n", {"C", "C.init"}),
        "c": ("a.c", "struct S { int a; };\nint f(void) { return 0; }\n", {"S", "f"}),
        "cpp": ("a.cpp", "class K { void m() {} };\n", {"K", "K.m"}),
        "ruby": ("a.rb", "class A\n  def f; end\nend\n", {"A", "A.f"}),
    }[lang]
    fi = parse_file(mk(tmp_path, one[0], one[1], lang), backend=backend)
    assert {s.qualname for s in fi.symbols} == one[2]


# ------------------------------------------------------------------ robustness / regression
GARBAGE = ["", "\x00\x01 {{{{ ((( \"\"\" ' `", "class {", "}}}}", "/* unterminated", "\"unterminated", "x" * 3000,
           "(" * 2000, "namespace {{{ class", "template <<<<", "#define", "#define \\\n\\\n", "typedef", "struct {",
           "enum class", "extern \"C\" {", "fun (", "def\nend\nend\n", "module\nclass\n", "<?php class {", "use ;;;",
           "public void (", "protocol {", "extension", "init(", "companion object", "operator()", "a::b::c(",
           "template <typename T> T f() {"]


@pytest.mark.parametrize("lang,ext", [("csharp", "cs"), ("php", "php"), ("kotlin", "kt"), ("swift", "swift"),
                                      ("c", "c"), ("cpp", "cpp"), ("ruby", "rb")])
def test_garbage_never_raises(tmp_path, backend, lang, ext):
    for k, t in enumerate(GARBAGE):
        fi = parse_file(mk(tmp_path, f"g{k}.{ext}", t, lang), backend=backend)
        for s in fi.symbols:
            assert 1 <= s.start_line <= s.end_line


def test_crlf_and_bom(tmp_path, backend):
    sf = mk(tmp_path, "a.cs", "\ufeffnamespace N\r\n{\r\n    public class A\r\n    {\r\n        void M() {}\r\n    }\r\n}\r\n",
            "csharp")
    fi = parse_file(sf, backend=backend)
    assert [(s.qualname, s.start_line, s.end_line) for s in fi.symbols] == [
        ("N", 1, 7), ("N.A", 3, 6), ("N.A.M", 5, 5)]


def test_overloads_get_suffixes(tmp_path, backend):
    fi = parse_file(mk(tmp_path, "a.cs", "class A {\n    void F(int a) {}\n    void F(string a) {}\n}\n", "csharp"),
                    backend=backend)
    assert [s.qualname for s in fi.symbols] == ["A", "A.F", "A.F#2"]


def test_csharp_namespace_import_maps_to_declaring_files(make_repo, backend):
    root = make_repo({
        "src/Core/Model.cs": "namespace Shop.Core\n{\n    public class Model {}\n}\n",
        "src/Core/Other.cs": "namespace Shop.Core\n{\n    public class Other {}\n}\n",
        "src/Web/Page.cs": "using Shop.Core;\nusing Shop.Missing;\nnamespace Shop.Web { public class Page {} }\n",
    })
    idx = build_index(root, scan(root), backend=backend)
    got = [(e.target, e.resolved_path) for e in idx.files["src/Web/Page.cs"].imports]
    assert ("Shop.Core", "src/Core/Model.cs") in got and ("Shop.Core", "src/Core/Other.cs") in got
    assert ("Shop.Missing", None) in got


def test_header_cpp_content_is_parsed_as_cpp(make_repo, backend):
    root = make_repo({"inc/a.h": "namespace n {\nclass K {\npublic:\n    void m() {}\n};\n}\n"})
    idx = build_index(root, scan(root), backend=backend)
    assert idx.files["inc/a.h"].file.language == "cpp"
    assert [s.qualname for s in idx.files["inc/a.h"].symbols] == ["n", "n.K", "n.K.m"]


def test_existing_languages_unaffected_and_unknown_still_empty(tmp_path, backend):
    fi = parse_file(mk(tmp_path, "a.lua", "function foo() end\n", "lua"), backend=backend)
    assert fi.symbols == [] and fi.references == [] and fi.imports == []
    py = parse_file(mk(tmp_path, "a.py", "def f():\n    return 1\n", "python"), backend=backend)
    assert [(s.qualname, s.kind) for s in py.symbols] == [("f", "function")]
