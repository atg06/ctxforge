"""Source parser (OZ-002, OZ-016): symbols, references and imports for 14 languages
(python, js/ts/tsx, go, rust, java + c#, php, kotlin, swift, c, c++, ruby).

Two interchangeable back ends produce the same :class:`~ctxforge.models.FileIndex`:

* **tree-sitter** (``tree_sitter`` + ``tree_sitter_language_pack``): exact syntax tree.
  ``tree_sitter_language_pack.get_language(name)`` returns a ``tree_sitter.Language``;
  it is wrapped in ``tree_sitter.Parser(language).parse(bytes)``.
* **regex**: masks comments/strings, then matches declaration headers and balances
  braces / indentation.  Used when tree-sitter is missing, the language is not
  supported, or ``CTXFORGE_BACKEND=regex``.

``CTXFORGE_BACKEND=treesitter`` forces tree-sitter (falls back to regex only if the
package is not importable).  Broken files never raise: worst case is an empty index.

OZ-016 conventions (c#, php, kotlin, swift, c, c++, ruby; both back ends emit identical ids):

* c#: ``namespace`` -> module (dotted name, file-scoped namespaces span the rest of the file); class / record /
  struct / interface / enum; methods, constructors and ``~Finalizers``; ``delegate`` -> type;
  ``const`` and ``static readonly`` fields -> const.  Properties, events and indexers are not symbols.
* php: braced ``namespace {}`` -> module (``namespace X;`` creates no symbol); class / interface / enum; ``trait``
  -> module; functions, methods, ``const`` (class and file level).
* kotlin: class / data class -> class, interface, ``enum class`` -> enum, ``object`` and ``companion object``
  (named ``Companion`` when unnamed) -> class; ``fun`` (method inside a type), ``const val``, ``typealias``.
* swift: class / actor -> class, struct, enum, protocol -> interface; ``extension X`` adds no symbol, its members
  become ``X.member`` (parent linked when ``X`` is defined in the same file); ``init`` / ``deinit`` are methods;
  top-level ``let`` -> const; ``typealias``.
* c / c++: ``#define`` with a value -> const, function-like macro -> function; struct / union / enum / class (c++),
  ``typedef`` (anonymous ``typedef struct {} T`` -> struct ``T``), ``using X = ..`` -> type, c++ ``namespace`` ->
  module; function definitions (out-of-line ``A::b`` -> method ``A.b``); prototypes only inside c++ class bodies
  and in header files; ``const`` / ``constexpr`` globals -> const.  An in-class declaration and its out-of-line
  definition in the same file get the usual ``#2`` suffix.
* ruby: module -> module, class, ``def`` (method inside a module / class, function at top level, ``def self.x`` ->
  method), ``class << self`` is transparent, constants -> const.

Known limits (regex back end; tree-sitter is exact): a second declaration on the same line as a previous one
(``var a: Int; func f() {}``), Ruby heredocs, and C/C++ macro-heavy code that does not parse as plain declarations.

Public API: :func:`parse_file`, :func:`build_index`, :func:`treesitter_available`.
Import resolution needs the full file list, so it happens in :func:`build_index`;
``parse_file`` returns unresolved :class:`ImportEdge` objects.
"""
from __future__ import annotations

import ast
import bisect
import os
import posixpath
import re
import textwrap
import threading
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional

from .models import EXTERNAL, FileIndex, ImportEdge, Reference, RepoIndex, SourceFile, Symbol

SUPPORTED_LANGUAGES = ("python", "javascript", "typescript", "tsx", "go", "rust", "java",
                       "csharp", "php", "kotlin", "swift", "c", "cpp", "ruby")
_NEW_LANGS = frozenset({"csharp", "php", "kotlin", "swift", "c", "cpp", "ruby"})  # OZ-016
_C_LANGS = ("c", "cpp")
_CONTAINER_KINDS = ("class", "struct", "enum", "interface", "module")
_TYPE_KINDS = ("class", "struct", "enum", "interface")
_JS_LANGS = ("javascript", "typescript", "tsx")

# --------------------------------------------------------------------------- noise lists

def _w(s: str) -> frozenset:
    return frozenset(s.split())

_KEYWORDS = {
    "python": _w("False None True and as assert async await break class continue def del elif else except "
                 "finally for from global if import in is lambda nonlocal not or pass raise return try while "
                 "with yield self cls match case"),
    "javascript": _w("break case catch class const continue debugger default delete do else export extends "
                     "false finally for function if import in instanceof let new null return super switch this "
                     "throw true try typeof var void while with yield async await of static get set undefined "
                     "from as"),
    "go": _w("break default func interface select case defer go map struct chan else goto package switch const "
             "fallthrough if range type continue for import return var nil true false iota"),
    "rust": _w("as async await break const continue crate dyn else enum extern false fn for if impl in let loop "
               "match mod move mut pub ref return self Self static struct super trait true type unsafe use where "
               "while"),
    "java": _w("abstract assert boolean break byte case catch char class const continue default do double else "
               "enum extends final finally float for goto if implements import instanceof int interface long "
               "native new package private protected public return short static strictfp super switch "
               "synchronized this throw throws transient try void volatile while var record null true false"),
}
_KEYWORDS["typescript"] = _KEYWORDS["tsx"] = _KEYWORDS["javascript"] | _w(
    "string number boolean any never unknown object symbol bigint interface type enum implements namespace "
    "declare readonly abstract public private protected keyof infer is")

_BUILTINS = {
    "python": _w("print len range str int float bool list dict set tuple object type isinstance issubclass super "
                 "enumerate zip map filter sorted reversed min max sum abs any all open repr hash id iter next "
                 "getattr setattr hasattr delattr callable format input vars dir bytes bytearray frozenset "
                 "property staticmethod classmethod Exception ValueError TypeError KeyError IndexError "
                 "RuntimeError AttributeError NotImplementedError StopIteration OSError ImportError "
                 "Optional List Dict Set Tuple Union Any Callable Iterable Iterator Sequence Type"),
    "javascript": _w("console Object Array String Number Boolean Symbol Promise Map Set WeakMap WeakSet JSON Math "
                     "Date RegExp Error TypeError RangeError parseInt parseFloat isNaN isFinite setTimeout "
                     "setInterval clearTimeout clearInterval require module exports window document process "
                     "globalThis Buffer length push pop map filter reduce forEach then catch toString"),
    "go": _w("string int int8 int16 int32 int64 uint uint8 uint16 uint32 uint64 uintptr float32 float64 bool byte "
             "rune error any append cap clear close complex copy delete imag len make max min new panic print "
             "println real recover fmt Println Printf Sprintf Errorf"),
    "rust": _w("Some None Ok Err Option Result Vec String Box Rc Arc str bool char i8 i16 i32 i64 i128 isize u8 "
               "u16 u32 u64 u128 usize f32 f64 println print eprintln format vec panic assert assert_eq "
               "unwrap clone into from new default drop"),
    "java": _w("String Object Integer Long Double Float Boolean Character Byte Short List Map Set ArrayList "
               "HashMap HashSet Optional System Math Override Deprecated SuppressWarnings FunctionalInterface "
               "Exception RuntimeException Class Iterable Collection Arrays Collections out println"),
}
_BUILTINS["typescript"] = _BUILTINS["tsx"] = _BUILTINS["javascript"]

_KEYWORDS.update({
    "csharp": _w("abstract as base bool break byte case catch char checked class const continue decimal default "
                 "delegate do double else enum event explicit extern false finally fixed float for foreach goto if "
                 "implicit in int interface internal is lock long namespace new null object operator out override "
                 "params private protected public readonly ref return sbyte sealed short sizeof stackalloc static "
                 "string struct switch this throw true try typeof uint ulong unchecked unsafe ushort using virtual "
                 "void volatile while var async await record init get set value when with yield nameof dynamic "
                 "partial global"),
    "php": _w("abstract and array as break callable case catch class clone const continue declare default die do "
              "echo else elseif empty enddeclare endfor endforeach endif endswitch endwhile enum eval exit extends "
              "final finally fn for foreach function global goto if implements include include_once instanceof "
              "insteadof interface isset list match namespace new null or print private protected public readonly "
              "require require_once return static switch throw trait try unset use var while xor yield true false "
              "self parent string int float bool void mixed iterable object never"),
    "kotlin": _w("as break class continue do else false for fun if in interface is null object package return "
                 "super this throw true try typealias typeof val var when while by catch constructor delegate "
                 "dynamic field file finally get import init param property receiver set setparam value where "
                 "abstract actual annotation companion const crossinline data enum expect external final infix "
                 "inline inner internal lateinit noinline open operator out override private protected public "
                 "reified sealed suspend tailrec vararg it"),
    "swift": _w("associatedtype class deinit enum extension fileprivate func import init inout internal let open "
                "operator private precedencegroup protocol public rethrows static struct subscript typealias var "
                "break case catch continue default defer do else fallthrough for guard if in repeat return throw "
                "switch where while Any as await catch false is nil self Self super throw throws true try async "
                "actor some any final lazy mutating nonmutating override required convenience weak unowned"),
    "c": _w("auto break case char const continue default do double else enum extern float for goto if inline int "
            "long register restrict return short signed sizeof static struct switch typedef union unsigned void "
            "volatile while NULL true false bool"),
    "ruby": _w("BEGIN END alias and begin break case class def defined do else elsif end ensure false for if in "
               "module next nil not or redo rescue retry return self super then true undef unless until when "
               "while yield __FILE__ __LINE__ __method__ lambda proc"),
})
_KEYWORDS["cpp"] = _KEYWORDS["c"] | _w(
    "alignas alignof and and_eq asm bitand bitor bool catch class compl concept consteval constexpr constinit "
    "const_cast co_await co_return co_yield decltype delete dynamic_cast explicit export false friend mutable "
    "namespace new noexcept not not_eq nullptr operator or or_eq private protected public reinterpret_cast "
    "requires static_assert static_cast template this thread_local throw true try typeid typename using virtual "
    "xor xor_eq override final")
_BUILTINS.update({
    "csharp": _w("String Object Int32 Int64 Double Boolean Console Math List Dictionary HashSet IEnumerable Task "
                 "Exception ArgumentException Nullable Func Action Tuple DateTime Guid Array Linq WriteLine "
                 "ToString Equals GetHashCode Add Count Length"),
    "php": _w("strlen count array_map array_filter array_merge in_array isset empty json_encode json_decode trim "
              "sprintf printf var_dump print_r implode explode str_replace substr strpos ucfirst Exception "
              "stdClass ArrayAccess Countable Iterator Traversable JsonSerializable"),
    "kotlin": _w("String Int Long Double Float Boolean Char Byte Short Unit Any Nothing List Map Set MutableList "
                 "MutableMap MutableSet Array Pair Triple Sequence Iterable Collection Exception Throwable println "
                 "print listOf mapOf setOf mutableListOf mutableMapOf arrayOf lazy require check error also apply "
                 "let run with takeIf takeUnless repeat"),
    "swift": _w("String Int Int8 Int16 Int32 Int64 UInt Double Float Bool Character Array Dictionary Set Optional "
                "Result Error Void Any AnyObject print debugPrint fatalError precondition assert Foundation "
                "map filter reduce forEach"),
    "c": _w("int char float double void long short unsigned signed size_t ssize_t FILE printf fprintf sprintf "
            "snprintf scanf malloc calloc realloc free memcpy memset memmove strlen strcmp strcpy strncpy strcat "
            "puts fopen fclose fread fwrite exit abort assert uint8_t uint16_t uint32_t uint64_t int8_t int16_t "
            "int32_t int64_t uintptr_t intptr_t ptrdiff_t stdin stdout stderr EOF"),
    "ruby": _w("puts print p require require_relative load include extend attr_reader attr_writer attr_accessor "
               "private public protected module_function raise new initialize to_s to_a to_h to_i to_sym each map "
               "select reject reduce inject nil? is_a? respond_to? freeze dup Array Hash String Integer Float "
               "Symbol Object Class Module Struct Comparable Enumerable Kernel Exception StandardError"),
})
_BUILTINS["cpp"] = _BUILTINS["c"] | _w("std string vector map set unordered_map unique_ptr shared_ptr make_unique "
                                       "make_shared cout cin cerr endl move forward size push_back begin end")


def _noise(lang: str, name: str) -> bool:
    return (len(name) < 2 or name in _KEYWORDS.get(lang, ()) or name in _BUILTINS.get(lang, ()))


# --------------------------------------------------------------------------- shared structs

@dataclass
class _Def:
    kind: str
    name: str
    start: int
    end: int
    sig: str
    doc: Optional[str] = None
    parent_idx: Optional[int] = None
    parent_name: Optional[str] = None     # unresolved owner type (go/rust methods)
    parent_scope: Optional[int] = None    # container idx in which parent_name is looked up
    name_key: object = None               # (byte|line,col) of the name token, to skip as reference


@dataclass
class _RawImport:
    target: str
    names: tuple = ()
    line: int = 1


@dataclass
class _RawRef:
    name: str
    line: int
    kind: str


def _dedent_continuation(sig: str, col: int) -> str:
    lines = sig.split("\n")
    out = [lines[0].strip()]
    for ln in lines[1:]:
        k = 0
        while k < col and k < len(ln) and ln[k] in " \t":
            k += 1
        out.append(ln[k:].rstrip())
    return "\n".join(out).strip()


def _first_line_sig(text: str) -> str:
    line = text.strip().split("\n", 1)[0].strip()
    return line.rstrip(";").rstrip()


def _py_string_value(text: str) -> str:
    try:
        v = ast.literal_eval(text.strip())
        if isinstance(v, bytes):
            v = v.decode("utf-8", "replace")
        if isinstance(v, str):
            import inspect
            return inspect.cleandoc(v)
    except Exception:
        pass
    t = text.strip()
    t = re.sub(r'^[rRuUbBfF]*("""|\'\'\'|"|\')', "", t)
    t = re.sub(r'("""|\'\'\'|"|\')$', "", t)
    return textwrap.dedent(t).strip()


_XML_TAG = re.compile(r"</?[A-Za-z][^<>]*>")


def _xml_doc(text: str) -> Optional[str]:
    """C# XML documentation: drop the tags, keep the prose (``<summary>x</summary>`` -> ``x``)."""
    lines = [_XML_TAG.sub("", ln).strip() for ln in text.split("\n")]
    lines = [re.sub(r"\s{2,}", " ", ln) for ln in lines]
    out = "\n".join(ln for ln in lines if ln).strip()
    return out or None


def _clean_comment_block(comments: list[str], xml: bool = False) -> Optional[str]:
    out: list[str] = []
    for c in comments:
        c = c.strip()
        if c.startswith("/*"):
            c = c[2:]
            if c.endswith("*/"):
                c = c[:-2]
            for ln in c.split("\n"):
                ln = ln.strip()
                ln = re.sub(r"^\*+\s?", "", ln) if ln.startswith("*") else ln
                out.append(ln.strip("*").strip() if ln.strip("*").strip() == "" else ln.rstrip())
        else:
            for ln in c.split("\n"):
                ln = ln.strip()
                ln = re.sub(r"^(///|//!|//|#)\s?", "", ln)
                out.append(ln.rstrip())
    text = "\n".join(out).strip()
    if xml and text:
        return _xml_doc(text)
    return text or None


# ============================================================================ OZ-016 shared helpers

_PRIMS_C = _w("void char short int long float double signed unsigned bool size_t auto")


def _cs_using(text: str) -> Optional[str]:
    m = re.search(r"\busing\s+(static\s+)?(?:[A-Za-z_]\w*\s*=\s*)?([A-Za-z_][\w.]*)\s*;", text)
    return (("static " if m.group(1) else "") + m.group(2)) if m else None


def _split_top(s: str, sep: str = ",") -> list[str]:
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch in "({[":
            depth += 1
        elif ch in ")}]":
            depth -= 1
        if ch == sep and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur)
    return out


def _php_uses(text: str) -> list[str]:
    """Fully qualified targets of one ``use`` statement (group use expanded, aliases dropped)."""
    m = re.search(r"\buse\s+(?:(?:function|const)\s+)?(.*?);", text, re.S)
    if not m:
        return []
    out: list[str] = []
    for part in _split_top(re.sub(r"\s+", " ", m.group(1)).strip()):
        part = part.strip()
        g = re.match(r"\\?([\w\\]*?)\\?\s*\{(.*)\}$", part)
        if g:
            for sub in _split_top(g.group(2)):
                sub = re.sub(r"^\s*(?:function|const)\s+", "", sub)
                sub = re.sub(r"\s+as\s+\w+\s*$", "", sub).strip().lstrip("\\")
                if sub:
                    out.append((g.group(1) + "\\" + sub) if g.group(1) else sub)
        else:
            nm = re.sub(r"\s+as\s+\w+\s*$", "", part).strip().lstrip("\\")
            if nm:
                out.append(nm)
    return out


_PHP_REQ = re.compile(r"\b(?:require_once|require|include_once|include)\b\s*\(?\s*"
                      r"(?:(__DIR__|dirname\s*\(\s*__FILE__\s*\))\s*\.\s*)?(['\"])([^'\"\n]+)\2")


def _php_req(text: str) -> Optional[str]:
    m = _PHP_REQ.search(text)
    return (("__DIR__" if m.group(1) else "") + m.group(3)) if m else None


def _kt_import(text: str) -> Optional[str]:
    m = re.search(r"\bimport\s+([\w.]+\*?)", text)
    return m.group(1) if m else None


def _swift_import(text: str) -> Optional[str]:
    m = re.search(r"\bimport\s+(?:(?:typealias|struct|class|enum|protocol|let|var|func)\s+)?([\w.]+)", text)
    return m.group(1) if m else None


def _rb_require(kind: str, path: str) -> str:
    if kind == "require_relative" and not path.startswith("."):
        return "./" + path
    return path


_RB_REQ = re.compile(r"^[ \t]*(require_relative|require|load)\b[ \t]*\(?[ \t]*(['\"])([^'\"\n]+)\2", re.M)


def _cxx_name(text: str) -> tuple[Optional[str], str]:
    """Split a (possibly qualified) C++ declarator name into (scope, name)."""
    t = re.sub(r"\s+", "", text)
    mo = re.search(r"(?:^|::)(operator.*)$", t)
    if mo:
        name = mo.group(1)
        head = t[:mo.start()]
    else:
        head, _, name = _strip_generics(t).rpartition("::")
    head = _strip_generics(head)
    scope = head.split("::")[-1] if head else None
    return (scope or None), name


def _c_decl_text(text: str) -> str:
    """Remove attribute noise (__attribute__((..)), [[..]], alignas(..), __declspec(..)) from a C/C++ header."""
    prev = None
    while prev != text:
        prev = text
        text = re.sub(r"__attribute__\s*\(\((?:[^()]|\([^()]*\))*\)\)|\[\[[^\]]*\]\]|"
                      r"(?:alignas|__declspec)\s*\([^()]*\)", " ", text)
    return text


_CXX_NAME_TAIL = re.compile(
    r"((?:[A-Za-z_]\w*(?:\s*<[^<>()]*>)?\s*::\s*)*(?:~\s*)?[A-Za-z_]\w*"
    r"|(?:[A-Za-z_]\w*\s*::\s*)*operator\s*(?:\(\s*\)|\[\s*\]|[^\s(\w]+))\s*$")


def _c_func_head(h0: str):
    """Analyse a C/C++ statement header (attributes removed).  Returns
    ``(prefix, name_text, params_offset)`` for the first top-level ``(`` or None."""
    p = h0.find("(")
    if p < 0:
        return None
    prefix = h0[:p]
    if re.search(r"\boperator\s*$", prefix) and re.match(r"\(\s*\)", h0[p:]):
        mm = re.match(r"\(\s*\)", h0[p:])
        p2 = p + mm.end()
        prefix = prefix + "()"
        p = h0.find("(", p2)
        if p < 0:
            return None
    mt = _CXX_NAME_TAIL.search(prefix.rstrip())
    if not mt:
        return None
    return prefix[:mt.start()], mt.group(1), p


# ============================================================================ tree-sitter backend

_ts_state: dict = {"checked": False, "ok": False, "parsers": {}}


def treesitter_available() -> bool:
    if not _ts_state["checked"]:
        _ts_state["checked"] = True
        try:
            import tree_sitter  # noqa: F401
            import tree_sitter_language_pack  # noqa: F401
            _ts_state["ok"] = True
        except Exception:
            _ts_state["ok"] = False
    return _ts_state["ok"]


def _ts_parser(lang: str):
    cache = _ts_state["parsers"]
    if lang not in cache:
        try:
            import tree_sitter
            import tree_sitter_language_pack as pack
            cache[lang] = tree_sitter.Parser(pack.get_language(lang))
        except Exception:
            cache[lang] = None
    return cache[lang]


_COMMENT_TYPES = frozenset({"comment", "line_comment", "block_comment", "multiline_comment"})
_MEMBER_TYPES = frozenset({"attribute", "member_expression", "selector_expression", "field_expression",
                           "scoped_identifier", "qualified_identifier", "member_access_expression"})
_PARAM_CONTAINERS = frozenset({"parameters", "formal_parameters", "lambda_parameters"})
_PARAM_NODES = frozenset({"typed_parameter", "default_parameter", "typed_default_parameter", "required_parameter",
                          "optional_parameter", "parameter_declaration", "variadic_parameter_declaration",
                          "parameter", "formal_parameter", "spread_parameter", "catch_formal_parameter",
                          "rest_pattern"})
_BINDING_PARENTS = frozenset({"assignment", "augmented_assignment", "assignment_expression", "variable_declarator",
                              "short_var_declaration", "let_declaration", "for_statement", "for_in_statement",
                              "for_expression"})
_IDENT_TYPES = frozenset({"identifier", "type_identifier", "property_identifier", "field_identifier",
                          "shorthand_property_identifier"})
_IDENT_EXTRA = {"php": frozenset({"name"}), "kotlin": frozenset({"simple_identifier"}),
                "swift": frozenset({"simple_identifier"}), "cpp": frozenset({"namespace_identifier"}),
                "ruby": frozenset({"constant"})}
_IMPORT_NODES = frozenset({"import_statement", "import_from_statement", "future_import_statement",
                           "import_declaration", "use_declaration", "export_statement_source"})


class _TSExtractor:
    def __init__(self, sf: SourceFile, lang: str, data: bytes, root):
        self.sf, self.lang, self.data, self.root = sf, lang, data, root
        self.defs: list[_Def] = []
        self.imports: list[_RawImport] = []
        self.refs: list[_RawRef] = []
        self.skip: set[int] = set()
        self.last_line = max(1, data.rstrip().count(b"\n") + 1)
        self.header = sf.path.lower().endswith((".h", ".hpp", ".hh", ".hxx"))
        self.ident_types = _IDENT_TYPES | _IDENT_EXTRA.get(lang, frozenset())

    # -- helpers
    def txt(self, n) -> str:
        return self.data[n.start_byte:n.end_byte].decode("utf-8", "replace")

    def span_txt(self, a: int, b: int) -> str:
        return self.data[a:b].decode("utf-8", "replace")

    @staticmethod
    def sline(n) -> int:
        return n.start_point[0] + 1

    @staticmethod
    def eline(n) -> int:
        r, c = n.end_point
        return r if (c == 0 and r > n.start_point[0]) else r + 1

    def sig_until(self, outer, body, start_byte: Optional[int] = None) -> str:
        a = outer.start_byte if start_byte is None else start_byte
        b = body.start_byte if body is not None else outer.end_byte
        raw = self.span_txt(a, b)
        col = outer.start_point[1]
        return _dedent_continuation(raw, col).rstrip().rstrip(";").rstrip()

    def add(self, kind: str, name_node, outer, sig: str, doc: Optional[str], parent_idx: Optional[int],
            parent_name: Optional[str] = None, parent_scope: Optional[int] = None,
            start_node=None, end_node=None, skip_all: bool = False) -> int:
        name = self.txt(name_node) if not isinstance(name_node, str) else name_node
        sn, en = start_node or outer, end_node or outer
        d = _Def(kind, name, self.sline(sn), self.eline(en), sig, doc, parent_idx, parent_name, parent_scope)
        if self.lang == "rust" and sn is outer and outer.children and outer.children[0].type == "attributes":
            d.start = outer.children[1].start_point[0] + 1 if len(outer.children) > 1 else d.start
        if not isinstance(name_node, str):
            if skip_all:
                self.skip_leaves(name_node, False)
            else:
                self.skip.add(name_node.start_byte)
        self.defs.append(d)
        return len(self.defs) - 1

    def skip_leaves(self, node, last_only: bool) -> None:
        """Mark identifier leaves of a (qualified) name so they are not reported as references."""
        if last_only:
            while node.child_count:
                node = node.children[-1]
            self.skip.add(node.start_byte)
            return
        stack = [node]
        while stack:
            n = stack.pop()
            if n.child_count == 0 or n.type in self.ident_types:
                self.skip.add(n.start_byte)
            else:
                stack.extend(n.children)

    def leading_comments(self, outer) -> Optional[str]:
        got: list[str] = []
        cur, want_row = outer, outer.start_point[0]
        prev = cur.prev_sibling
        if prev is None and self.lang == "ruby" and outer.parent is not None and \
                outer.parent.type == "body_statement":
            prev = outer.parent.prev_sibling   # the grammar hangs a leading comment on the enclosing module/class
        while prev is not None:
            if prev.type in _COMMENT_TYPES and prev.end_point[0] >= want_row - 1 and \
                    (prev.end_point[0] < want_row or prev.end_point[1] == 0 or True):
                if prev.end_point[0] == want_row and prev.start_point[0] == want_row and cur is not outer:
                    break
                got.append(self.txt(prev))
                want_row = prev.start_point[0]
                prev = prev.prev_sibling
                continue
            if prev.type == "attribute_item" and prev.end_point[0] >= want_row - 1:
                want_row = prev.start_point[0]
                prev = prev.prev_sibling
                continue
            break
        got.reverse()
        return _clean_comment_block(got, self.lang == "csharp") if got else None

    # -- driver
    def run(self) -> None:
        lang = self.lang
        try:
            if lang == "python":
                self.py_visit(self.root, None)
            elif lang in _JS_LANGS:
                self.js_visit(self.root, None, False)
            elif lang == "go":
                self.go_visit(self.root)
            elif lang == "rust":
                self.rs_visit(self.root, None, None, None)
            elif lang == "java":
                self.java_visit(self.root, None)
            elif lang == "csharp":
                self.cs_visit(self.root, None)
            elif lang == "php":
                self.php_visit(self.root, None)
            elif lang == "kotlin":
                self.kt_visit(self.root, None)
            elif lang == "swift":
                self.swift_visit(self.root, None)
            elif lang in _C_LANGS:
                self.c_visit(self.root, None, False)
            elif lang == "ruby":
                self.rb_visit(self.root, None)
        except RecursionError:
            pass
        self.collect_refs_and_imports()

    # ------------------------------------------------------------------ python
    _PY_DESCEND = frozenset({"if_statement", "elif_clause", "else_clause", "try_statement", "except_clause",
                             "except_group_clause", "finally_clause", "with_statement", "for_statement",
                             "while_statement", "block", "match_statement", "case_clause"})

    def py_visit(self, node, parent_idx: Optional[int]) -> None:
        for ch in node.children:
            t = ch.type
            if t == "decorated_definition":
                d = ch.child_by_field_name("definition")
                if d is not None and d.type in ("function_definition", "class_definition"):
                    self.py_def(d, ch, parent_idx)
            elif t in ("function_definition", "class_definition"):
                self.py_def(ch, ch, parent_idx)
            elif t in ("assignment", "expression_statement"):
                if parent_idx is None:
                    self.py_const(ch)
            elif t in self._PY_DESCEND:
                self.py_visit(ch, parent_idx)

    def py_const(self, node) -> None:
        a = node
        if a.type == "expression_statement":
            a = next((c for c in a.children if c.type == "assignment"), None)
        if a is None or a.type != "assignment":
            return
        left = a.child_by_field_name("left")
        if left is None or left.type != "identifier":
            return
        name = self.txt(left)
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", name):
            return
        text = self.txt(node)
        sig = text.strip() if "\n" not in text.strip() and len(text) <= 200 else _first_line_sig(text)
        self.add("const", left, node, sig, None, None)

    def py_def(self, d, outer, parent_idx: Optional[int]) -> None:
        name_n = d.child_by_field_name("name")
        body = d.child_by_field_name("body")
        if name_n is None:
            return
        if d.type == "class_definition":
            kind = "class"
        else:
            kind = "method" if (parent_idx is not None and self.defs[parent_idx].kind == "class") else "function"
        sig = self.sig_until(outer, body)
        sig = re.sub(r"\s*:\s*$", ":", sig) if not sig.endswith(":") else sig
        doc = None
        if body is not None:
            first = next((c for c in body.children if c.type not in ("comment",)), None)
            if first is not None:
                s = first
                if s.type == "expression_statement" and s.children:
                    s = s.children[0]
                if s.type in ("string", "docstring", "concatenated_string"):
                    doc = _py_string_value(self.txt(s))
        idx = self.add(kind, name_n, outer, sig, doc, parent_idx)
        if body is not None:
            self.py_visit(body, idx)

    # ------------------------------------------------------------------ js / ts / tsx
    def js_visit(self, node, parent_idx: Optional[int], in_class: bool) -> None:
        for ch in node.children:
            t = ch.type
            if t == "export_statement":
                decl = ch.child_by_field_name("declaration")
                if decl is not None:
                    self.js_decl(decl, ch, parent_idx)
            elif t == "ambient_declaration":
                for c2 in ch.children:
                    self.js_decl(c2, ch, parent_idx)
            else:
                self.js_decl(ch, ch, parent_idx)

    def js_decl(self, n, outer, parent_idx: Optional[int]) -> None:
        t = n.type
        doc = None
        if t in ("function_declaration", "generator_function_declaration"):
            name_n, body = n.child_by_field_name("name"), n.child_by_field_name("body")
            if name_n is None or body is None:
                return
            self.add("function", name_n, outer, self.sig_until(outer, body), self.leading_comments(outer),
                     parent_idx)
        elif t in ("class_declaration", "abstract_class_declaration"):
            name_n, body = n.child_by_field_name("name"), n.child_by_field_name("body")
            if name_n is None:
                return
            idx = self.add("class", name_n, outer, self.sig_until(outer, body), self.leading_comments(outer),
                           parent_idx)
            if body is not None:
                for m in body.children:
                    if m.type == "method_definition":
                        mn, mb = m.child_by_field_name("name"), m.child_by_field_name("body")
                        if mn is None or mb is None:
                            continue
                        self.add("method", mn, m, self.sig_until(m, mb), self.leading_comments(m), idx)
        elif t == "interface_declaration":
            name_n, body = n.child_by_field_name("name"), n.child_by_field_name("body")
            if name_n is not None:
                self.add("interface", name_n, outer, self.sig_until(outer, body), self.leading_comments(outer),
                         parent_idx)
        elif t == "enum_declaration":
            name_n, body = n.child_by_field_name("name"), n.child_by_field_name("body")
            if name_n is not None:
                self.add("enum", name_n, outer, self.sig_until(outer, body), self.leading_comments(outer),
                         parent_idx)
        elif t == "type_alias_declaration":
            name_n = n.child_by_field_name("name")
            if name_n is not None:
                self.add("type", name_n, outer, _first_line_sig(self.txt(outer)), self.leading_comments(outer),
                         parent_idx)
        elif t in ("internal_module", "module"):
            name_n, body = n.child_by_field_name("name"), n.child_by_field_name("body")
            if name_n is not None and body is not None:
                idx = self.add("module", name_n, outer, self.sig_until(outer, body), self.leading_comments(outer),
                               parent_idx)
                self.js_visit(body, idx, False)
        elif t == "expression_statement":
            # `namespace X {}` parses as expression_statement -> internal_module in some grammars
            for c in n.children:
                if c.type in ("internal_module", "module"):
                    self.js_decl(c, outer, parent_idx)
        elif t in ("lexical_declaration", "variable_declaration"):
            if parent_idx is not None and self.defs[parent_idx].kind != "module":
                return
            is_const = self.txt(n).lstrip().startswith("const")
            decls = [c for c in n.children if c.type == "variable_declarator"]
            for dc in decls:
                name_n, val = dc.child_by_field_name("name"), dc.child_by_field_name("value")
                if name_n is None or name_n.type != "identifier":
                    continue
                single = len(decls) == 1
                sn = outer if single else dc
                if val is not None and val.type in ("arrow_function", "function_expression", "function",
                                                    "generator_function"):
                    body = val.child_by_field_name("body")
                    start = outer.start_byte if single else dc.start_byte
                    a = self.span_txt(start, body.start_byte if body is not None else dc.end_byte)
                    sig = _dedent_continuation(a, outer.start_point[1]).rstrip().rstrip(";").rstrip()
                    self.add("function", name_n, outer, sig, self.leading_comments(outer), parent_idx,
                             start_node=sn, end_node=sn)
                elif is_const:
                    self.add("const", name_n, outer, _first_line_sig(self.txt(sn)), self.leading_comments(outer),
                             parent_idx, start_node=sn, end_node=sn)

    # ------------------------------------------------------------------ go
    def go_visit(self, root) -> None:
        for ch in root.children:
            t = ch.type
            if t == "function_declaration":
                nm, body = ch.child_by_field_name("name"), ch.child_by_field_name("body")
                if nm is not None:
                    self.add("function", nm, ch, self.sig_until(ch, body), self.leading_comments(ch), None)
            elif t == "method_declaration":
                nm, body = ch.child_by_field_name("name"), ch.child_by_field_name("body")
                recv = ch.child_by_field_name("receiver")
                rname = None
                if recv is not None:
                    tn = self._find_first(recv, ("type_identifier",))
                    rname = self.txt(tn) if tn is not None else None
                if nm is not None:
                    self.add("method", nm, ch, self.sig_until(ch, body), self.leading_comments(ch), None,
                             parent_name=rname, parent_scope=None)
            elif t == "type_declaration":
                specs = [c for c in ch.children if c.type in ("type_spec", "type_alias")]
                for sp in specs:
                    nm, ty = sp.child_by_field_name("name"), sp.child_by_field_name("type")
                    if nm is None:
                        continue
                    kind, cut = "type", None
                    if ty is not None and ty.type == "struct_type":
                        kind = "struct"
                        cut = next((c for c in ty.children if c.type == "field_declaration_list"), None)
                    elif ty is not None and ty.type == "interface_type":
                        kind = "interface"
                        cut = next((c for c in ty.children if c.type == "{"), None)
                    single = len(specs) == 1
                    outer = ch if single else sp
                    if cut is not None:
                        sig = self.sig_until(outer, cut)
                        if not single:
                            sig = "type " + sig
                    else:
                        sig = _first_line_sig(self.txt(outer))
                        if not single:
                            sig = "type " + sig
                    self.add(kind, nm, outer, sig, self.leading_comments(ch), None)
            elif t == "const_declaration":
                specs = [c for c in ch.children if c.type == "const_spec"]
                for sp in specs:
                    single = len(specs) == 1
                    sig = _first_line_sig(self.txt(ch if single else sp))
                    if not single:
                        sig = "const " + sig
                    for nm in sp.children_by_field_name("name"):
                        self.add("const", nm, ch if single else sp, sig, self.leading_comments(ch), None)

    def _find_first(self, node, types):
        stack = [node]
        while stack:
            n = stack.pop()
            if n.type in types:
                return n
            stack.extend(reversed(n.children))
        return None

    # ------------------------------------------------------------------ rust
    def _rs_start(self, n) -> int:
        for c in n.children:
            if c.type != "attributes":
                return c.start_byte
        return n.start_byte

    def _rs_doc(self, n) -> Optional[str]:
        docs: list[str] = []
        for c in n.children:
            if c.type == "attributes":
                for a in c.children:
                    if "doc_comment" in a.type:
                        docs.append(self.txt(a))
        if docs:
            return _clean_comment_block(docs)
        return self.leading_comments(n)

    def rs_visit(self, node, parent_idx, impl_type, scope_idx) -> None:
        for ch in node.children:
            t = ch.type
            nm, body = ch.child_by_field_name("name"), ch.child_by_field_name("body")
            if t in ("function_item", "function_signature_item"):
                if nm is None:
                    continue
                in_ctx = impl_type is not None or (parent_idx is not None and
                                                   self.defs[parent_idx].kind == "interface")
                sig = self.sig_until(ch, body, self._rs_start(ch))
                self.add("method" if in_ctx else "function", nm, ch, sig, self._rs_doc(ch), parent_idx,
                         parent_name=impl_type, parent_scope=scope_idx if impl_type else None)
            elif t in ("struct_item", "union_item", "enum_item", "trait_item", "type_item"):
                if nm is None:
                    continue
                kind = {"struct_item": "struct", "union_item": "struct", "enum_item": "enum",
                        "trait_item": "interface", "type_item": "type"}[t]
                cut = body if (body is not None and body.type in ("field_declaration_list", "enum_variant_list",
                                                                   "declaration_list")) else None
                sig = self.sig_until(ch, cut, self._rs_start(ch))
                idx = self.add(kind, nm, ch, sig, self._rs_doc(ch), parent_idx)
                if t == "trait_item" and body is not None:
                    self.rs_visit(body, idx, None, None)
            elif t in ("const_item", "static_item"):
                if nm is not None:
                    self.add("const", nm, ch, _first_line_sig(self.span_txt(self._rs_start(ch), ch.end_byte)),
                             self._rs_doc(ch), parent_idx)
            elif t == "mod_item":
                if nm is None:
                    continue
                if body is not None:
                    idx = self.add("module", nm, ch, self.sig_until(ch, body, self._rs_start(ch)),
                                   self._rs_doc(ch), parent_idx)
                    self.rs_visit(body, idx, None, None)
                else:
                    self.skip.add(nm.start_byte)
            elif t == "impl_item":
                ty = ch.child_by_field_name("type")
                if body is not None and ty is not None:
                    self.rs_visit(body, None, _rust_type_name(self.txt(ty)), parent_idx)

    # ------------------------------------------------------------------ java
    def java_visit(self, node, parent_idx: Optional[int]) -> None:
        kinds = {"class_declaration": "class", "interface_declaration": "interface", "enum_declaration": "enum",
                 "record_declaration": "class", "annotation_type_declaration": "interface"}
        for ch in node.children:
            t = ch.type
            nm, body = ch.child_by_field_name("name"), ch.child_by_field_name("body")
            if t in kinds:
                if nm is None:
                    continue
                idx = self.add(kinds[t], nm, ch, self.sig_until(ch, body), self.leading_comments(ch), parent_idx)
                if body is not None:
                    self.java_visit(body, idx)
            elif t == "enum_body_declarations":
                self.java_visit(ch, parent_idx)
            elif t in ("method_declaration", "constructor_declaration", "compact_constructor_declaration"):
                if nm is not None:
                    self.add("method", nm, ch, self.sig_until(ch, body), self.leading_comments(ch), parent_idx)
            elif t == "field_declaration":
                mods = next((c for c in ch.children if c.type == "modifiers"), None)
                mtxt = self.txt(mods) if mods is not None else ""
                in_iface = parent_idx is not None and self.defs[parent_idx].kind == "interface"
                if in_iface or (re.search(r"\bstatic\b", mtxt) and re.search(r"\bfinal\b", mtxt)):
                    for vd in ch.children_by_field_name("declarator"):
                        vn = vd.child_by_field_name("name")
                        if vn is not None:
                            self.add("const", vn, ch, _first_line_sig(self.txt(ch)), self.leading_comments(ch),
                                     parent_idx)

    # ================================================================== OZ-016 new languages
    def _first(self, node, *types):
        return next((c for c in node.children if c.type in types), None)

    @staticmethod
    def _same(a, b) -> bool:
        return a is not None and b is not None and a.start_byte == b.start_byte and a.end_byte == b.end_byte

    # ------------------------------------------------------------------ c#
    _CS_TYPES = {"class_declaration": "class", "struct_declaration": "struct", "interface_declaration": "interface",
                 "enum_declaration": "enum", "record_declaration": "class", "record_struct_declaration": "struct"}

    def cs_visit(self, node, parent_idx: Optional[int]) -> None:
        for ch in node.children:
            t = ch.type
            nm, body = ch.child_by_field_name("name"), ch.child_by_field_name("body")
            if t == "namespace_declaration" and nm is not None:
                idx = self.add("module", nm, ch, self.sig_until(ch, body), self.leading_comments(ch), parent_idx,
                               skip_all=True)
                if body is not None:
                    self.cs_visit(body, idx)
            elif t == "file_scoped_namespace_declaration" and nm is not None:
                idx = self.add("module", nm, ch, self.sig_until(ch, None), self.leading_comments(ch), parent_idx,
                               skip_all=True)
                self.defs[idx].end = max(self.last_line, self.defs[idx].start)
                parent_idx = idx
            elif t in self._CS_TYPES and nm is not None:
                kind = self._CS_TYPES[t]
                if t == "record_declaration" and re.search(r"\brecord\s+struct\b", self.span_txt(ch.start_byte, nm.start_byte)):
                    kind = "struct"
                idx = self.add(kind, nm, ch, self.sig_until(ch, body), self.leading_comments(ch),
                               parent_idx)
                if body is not None:
                    self.cs_visit(body, idx)
            elif t in ("method_declaration", "constructor_declaration") and nm is not None:
                b = body or self._first(ch, "arrow_expression_clause")
                self.add("method", nm, ch, self.sig_until(ch, b), self.leading_comments(ch), parent_idx)
            elif t == "destructor_declaration" and nm is not None:
                self.skip.add(nm.start_byte)
                b = body or self._first(ch, "arrow_expression_clause")
                self.add("method", "~" + self.txt(nm), ch, self.sig_until(ch, b), self.leading_comments(ch),
                         parent_idx)
            elif t == "delegate_declaration" and nm is not None:
                self.add("type", nm, ch, self.sig_until(ch, None), self.leading_comments(ch), parent_idx)
            elif t == "field_declaration":
                mods = [self.txt(c) for c in ch.children if c.type == "modifier"]
                if "const" in mods or ("static" in mods and "readonly" in mods):
                    vd = self._first(ch, "variable_declaration")
                    for d in (vd.children if vd is not None else ()):
                        dn = d.child_by_field_name("name") if d.type == "variable_declarator" else None
                        if dn is not None:
                            self.add("const", dn, ch, _first_line_sig(self.txt(ch)), self.leading_comments(ch),
                                     parent_idx)

    # ------------------------------------------------------------------ php
    _PHP_TYPES = {"class_declaration": "class", "interface_declaration": "interface",
                  "trait_declaration": "module", "enum_declaration": "enum"}

    def php_visit(self, node, parent_idx: Optional[int]) -> None:
        for ch in node.children:
            t = ch.type
            nm, body = ch.child_by_field_name("name"), ch.child_by_field_name("body")
            if t == "namespace_definition":
                if nm is not None and body is not None:
                    idx = self.add("module", nm, ch, self.sig_until(ch, body), self.leading_comments(ch),
                                   parent_idx, skip_all=True)
                    self.php_visit(body, idx)
            elif t in self._PHP_TYPES and nm is not None:
                idx = self.add(self._PHP_TYPES[t], nm, ch, self.sig_until(ch, body), self.leading_comments(ch),
                               parent_idx)
                if body is not None:
                    self.php_visit(body, idx)
            elif t == "function_definition" and nm is not None:
                self.add("function", nm, ch, self.sig_until(ch, body), self.leading_comments(ch), parent_idx)
            elif t == "method_declaration" and nm is not None:
                self.add("method", nm, ch, self.sig_until(ch, body), self.leading_comments(ch), parent_idx)
            elif t == "const_declaration":
                for el in ch.children:
                    if el.type == "const_element":
                        en = self._first(el, "name")
                        if en is not None:
                            self.add("const", en, ch, _first_line_sig(self.txt(ch)), self.leading_comments(ch),
                                     parent_idx)

    # ------------------------------------------------------------------ kotlin
    def kt_visit(self, node, parent_idx: Optional[int]) -> None:
        for ch in node.children:
            t = ch.type
            if t in ("class_declaration", "object_declaration"):
                nm = self._first(ch, "type_identifier")
                body = self._first(ch, "class_body", "enum_class_body")
                if nm is None:
                    continue
                kind = "class"
                if t == "class_declaration":
                    head = self.span_txt(ch.start_byte, nm.start_byte)
                    if re.search(r"\binterface\b", head):
                        kind = "interface"
                    elif re.search(r"\benum\b", head):
                        kind = "enum"
                idx = self.add(kind, nm, ch, self.sig_until(ch, body), self.leading_comments(ch), parent_idx)
                if body is not None:
                    self.kt_visit(body, idx)
            elif t == "companion_object":
                nm = self._first(ch, "type_identifier")
                body = self._first(ch, "class_body")
                idx = self.add("class", nm if nm is not None else "Companion", ch, self.sig_until(ch, body),
                               self.leading_comments(ch), parent_idx)
                if body is not None:
                    self.kt_visit(body, idx)
            elif t == "function_declaration":
                nm = self._first(ch, "simple_identifier")
                if nm is None:
                    continue
                body = self._first(ch, "function_body")
                in_type = parent_idx is not None and self.defs[parent_idx].kind in ("class", "interface", "enum")
                self.add("method" if in_type else "function", nm, ch, self.sig_until(ch, body),
                         self.leading_comments(ch), parent_idx)
            elif t == "property_declaration":
                mods = self._first(ch, "modifiers")
                if mods is not None and re.search(r"\bconst\b", self.txt(mods)):
                    vd = self._first(ch, "variable_declaration")
                    nm = self._first(vd, "simple_identifier") if vd is not None else None
                    if nm is not None:
                        self.add("const", nm, ch, _first_line_sig(self.txt(ch)), self.leading_comments(ch),
                                 parent_idx)
            elif t == "type_alias":
                nm = self._first(ch, "type_identifier")
                if nm is not None:
                    self.add("type", nm, ch, _first_line_sig(self.txt(ch)), self.leading_comments(ch), parent_idx)

    # ------------------------------------------------------------------ swift
    def swift_visit(self, node, parent_idx: Optional[int], impl: Optional[str] = None,
                    scope: Optional[int] = None) -> None:
        for ch in node.children:
            t = ch.type
            nm, body = ch.child_by_field_name("name"), ch.child_by_field_name("body")
            if t == "class_declaration" and nm is not None:
                kt = ch.child_by_field_name("declaration_kind")
                kw = kt.type if kt is not None else "class"
                if kw == "extension":
                    m = re.match(r"[A-Za-z_][\w.]*", self.txt(nm))
                    if m and body is not None:
                        self.swift_visit(body, None, m.group(0), parent_idx)
                    continue
                kind = {"struct": "struct", "enum": "enum"}.get(kw, "class")
                idx = self.add(kind, nm, ch, self.sig_until(ch, body), self.leading_comments(ch), parent_idx)
                if body is not None:
                    self.swift_visit(body, idx)
            elif t == "protocol_declaration" and nm is not None:
                idx = self.add("interface", nm, ch, self.sig_until(ch, body), self.leading_comments(ch), parent_idx)
                if body is not None:
                    self.swift_visit(body, idx)
            elif t in ("function_declaration", "protocol_function_declaration"):
                if nm is None or nm.type != "simple_identifier":
                    continue
                in_ctx = impl is not None or parent_idx is not None
                self.add("method" if in_ctx else "function", nm, ch, self.sig_until(ch, body),
                         self.leading_comments(ch), parent_idx, parent_name=impl,
                         parent_scope=scope if impl else None)
            elif t in ("init_declaration", "deinit_declaration"):
                self.add("method", "init" if t == "init_declaration" else "deinit", ch, self.sig_until(ch, body),
                         self.leading_comments(ch), parent_idx, parent_name=impl,
                         parent_scope=scope if impl else None)
            elif t == "typealias_declaration" and nm is not None:
                self.add("type", nm, ch, _first_line_sig(self.txt(ch)), self.leading_comments(ch), parent_idx,
                         parent_name=impl, parent_scope=scope if impl else None)
            elif t == "property_declaration" and parent_idx is None and impl is None:
                vb = self._first(ch, "value_binding_pattern")
                pat = ch.child_by_field_name("name")
                bn = pat.child_by_field_name("bound_identifier") if pat is not None else None
                if vb is not None and self.txt(vb).strip() == "let" and bn is not None:
                    self.add("const", bn, ch, _first_line_sig(self.txt(ch)), self.leading_comments(ch), parent_idx)

    # ------------------------------------------------------------------ c / c++
    _C_SPEC = {"struct_specifier": "struct", "union_specifier": "struct", "class_specifier": "class",
               "enum_specifier": "enum"}
    _C_NAME_NODES = frozenset({"identifier", "field_identifier", "qualified_identifier", "destructor_name",
                               "operator_name", "template_function", "type_identifier"})

    def c_visit(self, node, parent_idx: Optional[int], in_class: bool) -> None:
        for ch in node.children:
            self.c_decl(ch, ch, parent_idx, in_class)

    def c_find_fd(self, d):
        while d is not None:
            if d.type == "function_declarator":
                return d
            if d.type in ("pointer_declarator", "reference_declarator", "parenthesized_declarator",
                          "attributed_declarator"):
                nxt = d.child_by_field_name("declarator")
                if nxt is None:
                    nxt = next((c for c in d.children if c.is_named and c.type not in ("type_qualifier",
                                                                                        "ms_pointer_modifier")), None)
                d = nxt
            else:
                return None
        return None

    def c_decl_name(self, d):
        while d is not None and d.type not in ("identifier", "type_identifier", "field_identifier"):
            nxt = d.child_by_field_name("declarator")
            if nxt is None:
                nxt = next((c for c in d.children if c.is_named and c.type != "type_qualifier"), None)
            d = nxt
        return d

    def c_decl(self, n, outer, parent_idx: Optional[int], in_class: bool) -> None:
        t = n.type
        if t in ("preproc_ifdef", "preproc_if", "preproc_else", "preproc_elif", "preproc_elifdef"):
            for c in n.children:
                self.c_decl(c, c, parent_idx, in_class)
        elif t == "linkage_specification":
            b = n.child_by_field_name("body")
            if b is not None:
                if b.type == "declaration_list":
                    self.c_visit(b, parent_idx, in_class)
                else:
                    self.c_decl(b, b, parent_idx, in_class)
        elif t == "template_declaration":
            inner = next((c for c in reversed(n.children)
                          if c.is_named and c.type not in ("template_parameter_list", "comment")), None)
            if inner is not None:
                self.c_decl(inner, outer, parent_idx, in_class)
        elif t in ("preproc_def", "preproc_function_def"):
            nm = n.child_by_field_name("name")
            if nm is None or (t == "preproc_def" and n.child_by_field_name("value") is None):
                return
            sig = self.txt(n).strip().split("\n", 1)[0].rstrip("\\ \t")
            self.add("const" if t == "preproc_def" else "function", nm, n, sig, self.leading_comments(n), parent_idx)
        elif t == "namespace_definition":
            nm, body = n.child_by_field_name("name"), n.child_by_field_name("body")
            if body is None:
                return
            if nm is None:
                self.c_visit(body, parent_idx, False)
                return
            idx = self.add("module", nm, n, self.sig_until(n, body), self.leading_comments(outer), parent_idx,
                           skip_all=True)
            self.c_visit(body, idx, False)
        elif t == "function_definition":
            self.c_func(n, outer, parent_idx, in_class)
        elif t in self._C_SPEC:
            self.c_type(n, outer, parent_idx, None)
        elif t == "type_definition":
            self.c_typedef(n, outer, parent_idx)
        elif t in ("declaration", "field_declaration"):
            self.c_declaration(n, outer, parent_idx, in_class)
        elif t == "alias_declaration":
            nm = n.child_by_field_name("name")
            if nm is not None:
                self.add("type", nm, n, _first_line_sig(self.txt(outer)), self.leading_comments(outer), parent_idx)

    def c_type(self, n, outer, parent_idx, typedef) -> None:
        body = n.child_by_field_name("body")
        if body is None:
            return
        nm = n.child_by_field_name("name")
        kind = self._C_SPEC[n.type]
        if typedef is not None:
            tdef, dn = typedef
            if nm is None:
                nm = dn
            if nm is None:
                return
            head = " ".join(self.span_txt(tdef.start_byte, body.start_byte).split())
            tail = " ".join(self.span_txt(body.end_byte, tdef.end_byte).strip().rstrip(";").split())
            sig = f"{head} {{ ... }}" + (f" {tail}" if tail else "")
            self.add(kind, nm, tdef, sig, self.leading_comments(tdef), parent_idx)
            return
        if nm is None:
            return
        idx = self.add(kind, nm, outer, self.sig_until(outer, body), self.leading_comments(outer), parent_idx)
        if self.lang == "cpp" and kind in ("class", "struct"):
            self.c_visit(body, idx, True)

    def c_typedef(self, n, outer, parent_idx) -> None:
        ty = n.child_by_field_name("type")
        decls = n.children_by_field_name("declarator")
        dn = self.c_decl_name(decls[0]) if decls else None
        if ty is not None and ty.type in self._C_SPEC and ty.child_by_field_name("body") is not None:
            self.c_type(ty, outer, parent_idx, (n, dn))
        elif dn is not None:
            self.add("type", dn, n, _first_line_sig(self.txt(n)), self.leading_comments(n), parent_idx)

    def c_func(self, n, outer, parent_idx, in_class: bool, body=...) -> None:
        fd = self.c_find_fd(n.child_by_field_name("declarator"))
        if fd is None:
            return
        nn = fd.child_by_field_name("declarator")
        if nn is None or nn.type not in self._C_NAME_NODES:
            return
        scope, name = _cxx_name(self.txt(nn))
        if not name:
            return
        if body is ...:
            body = n.child_by_field_name("body")
        qualified = scope is not None and not in_class
        self.skip_leaves(nn, True)
        self.add("method" if (in_class or scope is not None) else "function", name, outer,
                 self.sig_until(outer, body), self.leading_comments(outer),
                 None if qualified else parent_idx, parent_name=scope if qualified else None,
                 parent_scope=parent_idx if qualified else None)

    def c_declaration(self, n, outer, parent_idx, in_class: bool) -> None:
        ty = n.child_by_field_name("type")
        decls = n.children_by_field_name("declarator")
        if ty is not None and ty.type in self._C_SPEC and ty.child_by_field_name("body") is not None and not decls:
            self.c_type(ty, outer, parent_idx, None)
            return
        if decls and (in_class or self.header):
            d0 = decls[0]
            if d0.type != "init_declarator":
                fd = self.c_find_fd(d0)
                if fd is not None:
                    self.c_func(n, outer, parent_idx, in_class, body=None)
                    return
        if in_class:
            return
        quals = [self.txt(c) for c in n.children if c.type == "type_qualifier"]
        if any(q in ("const", "constexpr") for q in quals):
            for d in decls:
                if d.type == "init_declarator":
                    dn = self.c_decl_name(d.child_by_field_name("declarator"))
                    if dn is not None:
                        self.add("const", dn, n, _first_line_sig(self.txt(n)), self.leading_comments(outer),
                                 parent_idx)
                    break

    # ------------------------------------------------------------------ ruby
    def rb_visit(self, node, parent_idx: Optional[int]) -> None:
        for ch in node.children:
            t = ch.type
            if t in ("module", "class"):
                nm, body = ch.child_by_field_name("name"), ch.child_by_field_name("body")
                if nm is None:
                    continue
                idx = self.add("module" if t == "module" else "class", nm, ch, _first_line_sig(self.txt(ch)),
                               self.leading_comments(ch), parent_idx, skip_all=True)
                if body is not None:
                    self.rb_visit(body, idx)
            elif t == "singleton_class":
                body = ch.child_by_field_name("body")
                if body is not None:
                    self.rb_visit(body, parent_idx)
            elif t in ("method", "singleton_method"):
                self.rb_def(ch, ch, parent_idx)
            elif t == "assignment":
                left = ch.child_by_field_name("left")
                if left is not None and left.type == "constant":
                    self.add("const", left, ch, _first_line_sig(self.txt(ch)), self.leading_comments(ch),
                             parent_idx)
            elif t == "call":
                args = ch.child_by_field_name("arguments")
                if args is not None:
                    for a in args.children:
                        if a.type in ("method", "singleton_method"):
                            self.rb_def(a, ch, parent_idx)

    def rb_def(self, d, outer, parent_idx) -> None:
        nm = d.child_by_field_name("name")
        if nm is None:
            return
        self.add("method" if parent_idx is not None else "function", nm, d, _first_line_sig(self.txt(d)),
                 self.leading_comments(outer), parent_idx)

    # ------------------------------------------------------------------ references + imports
    def _is_field(self, parent, node, *fields) -> bool:
        for f in fields:
            c = parent.child_by_field_name(f)
            if c is not None and c.start_byte == node.start_byte and c.end_byte == node.end_byte:
                return True
        return False

    def collect_refs_and_imports(self) -> None:
        lang = self.lang
        stack = [self.root]
        while stack:
            n = stack.pop()
            t = n.type
            if lang in _NEW_LANGS:
                if self.new_node(n):
                    continue
                if t in self.ident_types:
                    self.take_ident_new(n)
                elif n.child_count:
                    stack.extend(reversed(n.children))
                continue
            if t in ("package_declaration", "package_clause"):
                continue
            if t in _IMPORT_NODES or (t == "export_statement" and n.child_by_field_name("source") is not None):
                self.take_import(n)
                continue
            if t == "mod_item" and n.child_by_field_name("body") is None:
                nm = n.child_by_field_name("name")
                if nm is not None:
                    self.imports.append(_RawImport("mod " + self.txt(nm), (), self.sline(n)))
                continue
            if lang in _JS_LANGS and t == "call_expression":
                fn = n.child_by_field_name("function")
                args = n.child_by_field_name("arguments")
                if fn is not None and args is not None and fn.type in ("identifier", "import") \
                        and self.txt(fn) in ("require", "import"):
                    first = next((c for c in args.children if c.type == "string"), None)
                    if first is not None:
                        self.imports.append(_RawImport(self.txt(first).strip("'\"`"), (), self.sline(n)))
            if t in _IDENT_TYPES:
                self.take_ident(n)
            elif n.child_count:
                stack.extend(reversed(n.children))

    # ------------------------------------------------------------------ OZ-016 references + imports
    def add_import(self, target: Optional[str], line: int, ref_last: bool = True) -> None:
        if not target:
            return
        self.imports.append(_RawImport(target, (), line))
        last = re.split(r"[.\\]", target.replace("static ", ""))[-1]
        if ref_last and last and last != "*" and not _noise(self.lang, last) and self.lang != "swift":
            self.refs.append(_RawRef(last, line, "import"))

    def new_node(self, n) -> bool:
        """Imports / package headers of the OZ-016 languages.  True = subtree consumed."""
        lang, t, line = self.lang, n.type, n.start_point[0] + 1
        if lang == "csharp":
            if t == "using_directive":
                self.add_import(_cs_using(self.txt(n)), line)
                return True
        elif lang == "php":
            if t == "namespace_use_declaration":
                for tgt in _php_uses(self.txt(n)):
                    self.add_import(tgt, line)
                return True
            if t in ("require_expression", "require_once_expression", "include_expression",
                     "include_once_expression"):
                self.add_import(_php_req(self.txt(n)), line, False)
                return True
            if t == "namespace_definition" and n.child_by_field_name("body") is None:
                return True
        elif lang == "kotlin":
            if t == "package_header":
                return True
            if t == "import_header":
                self.add_import(_kt_import(self.txt(n)), line)
                return True
        elif lang == "swift":
            if t == "import_declaration":
                self.add_import(_swift_import(self.txt(n)), line)
                return True
        elif lang in _C_LANGS:
            if t == "preproc_include":
                p = n.child_by_field_name("path")
                if p is not None:
                    raw = self.txt(p).strip()
                    self.imports.append(_RawImport(raw[1:-1] if raw.startswith('"') else raw, (), line))
                return True
        elif lang == "ruby":
            if t == "call":
                mn, args = n.child_by_field_name("method"), n.child_by_field_name("arguments")
                if mn is not None and args is not None and self.txt(mn) in ("require", "require_relative", "load"):
                    first = next((c for c in args.children if c.type == "string"), None)
                    if first is not None:
                        sc = next((c for c in first.children if c.type == "string_content"), None)
                        self.imports.append(_RawImport(_rb_require(self.txt(mn), self.txt(sc) if sc is not None
                                                                   else self.txt(first).strip("'\"")), (), line))
                        return True
        return False

    _NAV_FIRST = frozenset({"generic_name", "template_function", "template_type"})
    _NAV_NAME = frozenset({"member_access_expression", "qualified_identifier", "scope_resolution",
                           "member_binding_expression"})
    _NAV_LAST = frozenset({"navigation_expression", "navigation_suffix", "qualified_name"})

    def tail_of(self, p):
        t = p.type
        if t in self._NAV_FIRST:
            return next((c for c in p.children if c.is_named), None)
        if t in self._NAV_NAME:
            return p.child_by_field_name("name")
        if t == "field_expression":
            return p.child_by_field_name("field")
        if t in self._NAV_LAST:
            named = [c for c in p.children if c.is_named]
            return named[-1] if named else None
        return None

    def callee_of(self, p):
        t, lang = p.type, self.lang
        if t == "call_expression" and lang in ("kotlin", "swift"):
            return next((c for c in p.children if c.is_named), None)
        if t in ("invocation_expression", "function_call_expression", "call_expression"):
            return p.child_by_field_name("function")
        if t in ("member_call_expression", "nullsafe_member_call_expression", "scoped_call_expression"):
            return p.child_by_field_name("name")
        if t == "object_creation_expression":
            if lang == "csharp":
                return p.child_by_field_name("type")
            return next((c for c in p.children if c.type in ("name", "qualified_name")), None)
        if t == "call" and lang == "ruby":
            return p.child_by_field_name("method")
        return None

    def is_callee(self, n) -> bool:
        cur, p = n, n.parent
        while p is not None and (p.type in self._NAV_FIRST or p.type in self._NAV_NAME or p.type in self._NAV_LAST
                                 or p.type == "field_expression") and self._same(self.tail_of(p), cur):
            cur, p = p, p.parent
        if p is None:
            return False
        return self._same(self.callee_of(p), cur)

    _DECL_PARENTS = {
        "csharp": frozenset({"parameter", "variable_declarator", "property_declaration", "enum_member_declaration",
                             "type_parameter", "local_function_statement", "catch_declaration", "event_declaration",
                             "name_equals"}),
        "php": frozenset({"variable_name", "namespace_name", "namespace_use_clause", "namespace_aliasing_clause",
                          "const_element", "enum_case", "named_label_statement"}),
        "kotlin": frozenset({"parameter", "class_parameter", "variable_declaration", "enum_entry", "type_parameter",
                             "import_alias", "lambda_parameters", "multi_variable_declaration"}),
        "swift": frozenset({"parameter", "pattern", "enum_entry", "type_parameter", "lambda_parameter",
                            "value_binding_pattern"}),
        "ruby": frozenset({"method_parameters", "block_parameters", "lambda_parameters", "optional_parameter",
                           "keyword_parameter", "splat_parameter", "hash_splat_parameter", "block_parameter",
                           "destructured_parameter"}),
    }
    _C_DECLARATORS = frozenset({"pointer_declarator", "reference_declarator", "array_declarator",
                                "parenthesized_declarator", "init_declarator", "function_declarator",
                                "attributed_declarator"})
    _C_DECL_OWNERS = frozenset({"parameter_declaration", "optional_parameter_declaration", "declaration",
                                "field_declaration", "variable_parameter_declaration", "type_definition"})

    def is_decl_ident(self, n, p) -> bool:
        lang, pt = self.lang, p.type
        if lang in _C_LANGS:
            if pt in ("preproc_params", "preproc_def", "preproc_function_def", "enumerator", "type_parameter_declaration",
                      "namespace_definition", "alias_declaration", "labeled_statement", "goto_statement"):
                return True
            cur = n
            while cur.parent is not None and cur.parent.type in self._C_DECLARATORS and \
                    self._is_field(cur.parent, cur, "declarator"):
                cur = cur.parent
            par = cur.parent
            if par is not None and par.type in self._C_DECL_OWNERS and self._is_field(par, cur, "declarator"):
                return True
            if pt in ("struct_specifier", "class_specifier", "union_specifier", "enum_specifier") and \
                    self._is_field(p, n, "name") and p.child_by_field_name("body") is not None:
                return True
            return False
        pset = self._DECL_PARENTS.get(lang)
        if not pset or pt not in pset:
            return False
        if lang == "csharp":
            return self._is_field(p, n, "name")
        if lang == "php":
            return True
        if lang in ("kotlin", "swift", "ruby"):
            first = next((c for c in p.children if c.type == n.type), None)
            return first is None or first.start_byte == n.start_byte or lang != "kotlin"
        return False

    def take_ident_new(self, n) -> None:
        if n.start_byte in self.skip:
            return
        p, name, lang = n.parent, self.txt(n), self.lang
        if p is None or _noise(lang, name):
            return
        pt = p.type
        if self.is_decl_ident(n, p):
            return
        if lang == "ruby" and pt == "assignment" and self._is_field(p, n, "left"):
            return
        if lang == "csharp" and pt == "name_colon":
            return
        self.refs.append(_RawRef(name, n.start_point[0] + 1, "call" if self.is_callee(n) else "name"))

    def take_ident(self, n) -> None:
        if n.start_byte in self.skip:
            return
        p = n.parent
        name = self.txt(n)
        if p is None or _noise(self.lang, name):
            return
        pt = p.type
        if pt in _PARAM_CONTAINERS:
            return
        if pt in _PARAM_NODES and (self._is_field(p, n, "name", "pattern") or
                                   (pt == "typed_parameter" and n.prev_named_sibling is None)):
            return
        if pt in _BINDING_PARENTS and self._is_field(p, n, "left", "name", "pattern"):
            return
        if pt == "expression_list" and p.parent is not None and p.parent.type in (
                "short_var_declaration", "assignment_statement") and self._is_field(p.parent, p, "left"):
            return
        if pt in ("keyword_argument",) and self._is_field(p, n, "name"):
            return
        kind = "name"
        if pt in ("call", "call_expression", "new_expression", "macro_invocation") and \
                self._is_field(p, n, "function", "constructor", "macro"):
            kind = "call"
        elif pt in ("method_invocation",) and self._is_field(p, n, "name"):
            kind = "call"
        elif pt == "object_creation_expression" and self._is_field(p, n, "type"):
            kind = "call"
        elif pt in _MEMBER_TYPES:
            g = p.parent
            if g is not None and g.type in ("call", "call_expression", "new_expression") and \
                    self._is_field(g, p, "function", "constructor") and \
                    self._is_field(p, n, "attribute", "property", "field", "name"):
                kind = "call"
        self.refs.append(_RawRef(name, n.start_point[0] + 1, kind))

    def take_import(self, n) -> None:
        lang, line = self.lang, self.sline(n)
        t = n.type
        if lang == "python":
            if t == "import_statement":
                for nm in n.children_by_field_name("name"):
                    tgt = nm.child_by_field_name("name") if nm.type == "aliased_import" else nm
                    if tgt is not None:
                        self.imports.append(_RawImport(self.txt(tgt), (), line))
            elif t in ("import_from_statement",):
                mod = n.child_by_field_name("module_name")
                names = []
                for nm in n.children_by_field_name("name"):
                    tgt = nm.child_by_field_name("name") if nm.type == "aliased_import" else nm
                    if tgt is not None:
                        names.append(self.txt(tgt))
                if mod is not None:
                    self.imports.append(_RawImport(self.txt(mod), tuple(names), line))
                for nm in names:
                    self.refs.append(_RawRef(nm.split(".")[-1], line, "import"))
        elif lang in _JS_LANGS:
            src = n.child_by_field_name("source")
            if src is not None:
                names = []
                for c in self._walk(n):
                    if c.type == "import_specifier":
                        nn = c.child_by_field_name("name")
                        if nn is not None:
                            names.append(self.txt(nn))
                    elif c.type == "import_clause":
                        d = next((x for x in c.children if x.type == "identifier"), None)
                        if d is not None:
                            names.append(self.txt(d))
                self.imports.append(_RawImport(self.txt(src).strip("'\"`"), tuple(names), line))
                for nm in names:
                    if not _noise(lang, nm):
                        self.refs.append(_RawRef(nm, line, "import"))
        elif lang == "go":
            for c in self._walk(n):
                if c.type == "import_spec":
                    p = c.child_by_field_name("path")
                    if p is not None:
                        self.imports.append(_RawImport(self.txt(p).strip('"`'), (), self.sline(c)))
        elif lang == "rust":
            for path in _rust_expand_use(self.txt(n)):
                self.imports.append(_RawImport(path, (), line))
        elif lang == "java":
            m = re.search(r"import\s+(static\s+)?([\w.]+(?:\.\*)?)\s*;", self.txt(n))
            if m:
                self.imports.append(_RawImport(("static " if m.group(1) else "") + m.group(2), (), line))
                last = m.group(2).split(".")[-1]
                if last != "*" and not _noise(lang, last):
                    self.refs.append(_RawRef(last, line, "import"))

    @staticmethod
    def _walk(node):
        stack = [node]
        while stack:
            n = stack.pop()
            yield n
            stack.extend(reversed(n.children))


_TLS = threading.local()   # tree of the most recent tree-sitter parse (consumed by _parse_raw, same thread)


def _extract_treesitter(sf: SourceFile, text: str):
    parser = _ts_parser(sf.language)
    if parser is None:
        return None
    data = text.encode("utf-8", "replace")
    tree = parser.parse(data)
    ex = _TSExtractor(sf, sf.language, data, tree.root_node)
    ex.run()
    _TLS.root, _TLS.data = tree.root_node, data
    return ex.defs, ex.refs, ex.imports


# ============================================================================ rust helpers (shared)

def _strip_generics(s: str) -> str:
    depth, out = 0, []
    for ch in s:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return "".join(out)


def _rust_type_name(s: str) -> Optional[str]:
    s = _strip_generics(s).replace("&", " ").replace("mut ", " ").replace("dyn ", " ")
    s = s.strip().split(" where ")[0].strip()
    m = re.search(r"([A-Za-z_]\w*)\s*$", s.split("::")[-1]) if s else None
    return m.group(1) if m else None


def _rust_expand_use(text: str) -> list[str]:
    m = re.search(r"\buse\s+(.*?);", text, re.S)
    body = m.group(1) if m else text
    body = re.sub(r"\s+as\s+\w+", "", body)
    body = re.sub(r"\s+", "", body)

    def expand(s: str) -> list[str]:
        i = s.find("{")
        if i < 0:
            return [s] if s else []
        prefix = s[:i]
        depth, j, parts, cur = 0, i + 1, [], ""
        while j < len(s):
            c = s[j]
            if c == "{":
                depth += 1
            elif c == "}":
                if depth == 0:
                    break
                depth -= 1
            if c == "," and depth == 0:
                parts.append(cur)
                cur = ""
            else:
                cur += c
            j += 1
        parts.append(cur)
        out: list[str] = []
        for p in parts:
            if not p:
                continue
            if p == "self":
                out.append(prefix.rstrip(":"))
                continue
            out.extend(expand(prefix + p))
        return out

    res = []
    for p in expand(body):
        p = p.rstrip(":")
        if p.endswith("::*"):
            p = p[:-3]
        if p and p not in res:
            res.append(p)
    return res


# ============================================================================ regex backend

def _build_mask_regex(lang: str) -> re.Pattern:
    if lang == "python":
        pat = (r'(?P<c>#[^\n]*)|(?P<s>(?:[rRbBuUfF]{1,2})?(?:"""(?:\\.|[^\\])*?"""|\'\'\'(?:\\.|[^\\])*?\'\'\''
               r'|"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'))')
    elif lang == "go":
        pat = (r'(?P<c>//[^\n]*|/\*.*?\*/)|(?P<s>"(?:\\.|[^"\\\n])*"|`[^`]*`|\'(?:\\.|[^\'\\\n])+\')')
    elif lang == "rust":
        pat = (r'(?P<c>//[^\n]*|/\*.*?\*/)|(?P<s>b?r(?P<h>#*)".*?"(?P=h)|b?"(?:\\.|[^"\\])*"'
               r'|b?\'(?:\\.|[^\'\\\n])\')')
    elif lang == "java":
        pat = (r'(?P<c>//[^\n]*|/\*.*?\*/)|(?P<s>"""(?:\\.|[^\\])*?"""|"(?:\\.|[^"\\\n])*"'
               r'|\'(?:\\.|[^\'\\\n])+\')')
    elif lang == "csharp":
        pat = (r'(?P<c>//[^\n]*|/\*.*?\*/)|(?P<s>\$?@"(?:""|[^"])*"|@\$"(?:""|[^"])*"|"""(?:\\.|[^\\])*?"""'
               r'|\$?"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])+\')')
    elif lang == "php":
        pat = (r'(?P<c>//[^\n]*|#(?!\[)[^\n]*|/\*.*?\*/)|(?P<s>"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')')
    elif lang == "kotlin":
        pat = (r'(?P<c>//[^\n]*|/\*.*?\*/)|(?P<s>"""(?:\\.|[^\\])*?"""|"(?:\\.|[^"\\\n])*"'
               r'|\'(?:\\.|[^\'\\\n])+\')')
    elif lang == "swift":
        pat = (r'(?P<c>//[^\n]*|/\*.*?\*/)|(?P<s>"""(?:\\.|[^\\])*?"""|"(?:\\.|[^"\\\n])*")')
    elif lang in ("c", "cpp"):
        pat = (r'(?P<c>//[^\n]*|/\*.*?\*/)|(?P<s>R"(?P<h>[^()\\\s]{0,16})\(.*?\)(?P=h)"|"(?:\\.|[^"\\\n])*"'
               r'|\'(?:\\[^\'\n]{1,8}|[^\'\\\n])\')')
    elif lang == "ruby":
        pat = (r'(?P<c>^=begin\b.*?^=end\b[^\n]*|#[^\n]*)|(?P<s>"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\')')
    else:  # js / ts / tsx
        pat = (r'(?P<c>//[^\n]*|/\*.*?\*/)|(?P<s>"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\''
               r'|`(?:\\.|[^`\\])*`)')
    return re.compile(pat, re.S | re.M if lang == "ruby" else re.S)


_MASK_RES: dict[str, re.Pattern] = {}


def _blank(s: str) -> str:
    return re.sub(r"[^\n]", " ", s)


def _mask(text: str, lang: str, blank_strings: bool) -> str:
    rx = _MASK_RES.get(lang)
    if rx is None:
        rx = _MASK_RES[lang] = _build_mask_regex("tsx" if lang in _JS_LANGS else lang)

    def repl(m: re.Match) -> str:
        s = m.group(0)
        if m.group("c") is not None:
            return _blank(s)
        if not blank_strings:
            return s
        q = min(i for i in (s.find('"'), s.find("'"), s.find("`")) if i >= 0)
        dl = 3 if s[q:q + 3] in ('"""', "'''") and len(s) - q >= 6 else 1
        if len(s) - q < 2 * dl:
            return _blank(s)
        return _blank(s[:q]) + s[q:q + dl] + _blank(s[q + dl:len(s) - dl]) + s[len(s) - dl:]

    return rx.sub(repl, text)


class _RegexScanner:
    def __init__(self, sf: SourceFile, text: str):
        self.sf, self.lang = sf, sf.language
        self.raw = text
        self.m = _mask(text, self.lang, True)
        self.mc = _mask(text, self.lang, False)  # comments blanked, strings kept
        self.rlines = text.split("\n")
        self.mlines = self.m.split("\n")
        self.starts = [0]
        for ln in self.rlines[:-1]:
            self.starts.append(self.starts[-1] + len(ln) + 1)
        self.defs: list[_Def] = []
        self.imports: list[_RawImport] = []
        self.refs: list[_RawRef] = []
        self.import_lines: set[int] = set()
        self._from: dict[int, int] = {}
        self.header = sf.path.lower().endswith((".h", ".hpp", ".hh", ".hxx"))
        self.name_pos: set[tuple[int, int]] = set()
        self.match: dict[int, int] = {}
        if self.lang != "python":
            st: list[int] = []
            for mm in re.finditer(r"[{}]", self.m):
                if mm.group() == "{":
                    st.append(mm.start())
                elif st:
                    self.match[st.pop()] = mm.start()

    # -- offsets
    def line_of(self, off: int) -> int:
        return bisect.bisect_right(self.starts, off) - 1  # 0-based

    def add(self, kind, name, start_l, end_l, sig, doc, parent_idx, name_off=None, parent_name=None,
            parent_scope=None) -> int:
        d = _Def(kind, name, start_l + 1, max(end_l, start_l) + 1, sig, doc, parent_idx, parent_name, parent_scope)
        if name_off is not None:
            ln = self.line_of(name_off)
            self.name_pos.add((ln, name_off - self.starts[ln]))
        self.defs.append(d)
        return len(self.defs) - 1

    def run(self) -> None:
        lang = self.lang
        try:
            if lang == "python":
                self.scan_python()
            elif lang in _JS_LANGS:
                self.scan_js(0, len(self.mlines), None, False)
            elif lang == "go":
                self.scan_go()
            elif lang == "rust":
                self.scan_rust(0, len(self.mlines), None, None, None)
            elif lang == "java":
                self.scan_java(0, len(self.mlines), None)
            elif lang == "csharp":
                self.scan_cs(0, len(self.mlines), None)
            elif lang == "php":
                self.scan_php(0, len(self.mlines), None)
            elif lang == "kotlin":
                self.scan_kt(0, len(self.mlines), None)
            elif lang == "swift":
                self.scan_swift(0, len(self.mlines), None)
            elif lang in _C_LANGS:
                self.scan_c(0, len(self.m), None)
            elif lang == "ruby":
                self.scan_ruby(0, len(self.mlines), None)
            self.scan_imports()
            self.scan_refs()
        except RecursionError:
            pass

    # -- generic header helpers --------------------------------------------------------
    def find_body(self, search_off: int, stop_newline: bool = False):
        """Return (sig_end, end_off, has_body). Skips type-literal braces."""
        m, n = self.m, len(self.m)
        depth, i = 0, search_off
        while i < n:
            c = m[i]
            if c in "([":
                depth += 1
            elif c in ")]":
                depth = max(0, depth - 1)
            elif c == "{" and depth == 0:
                j = i - 1
                while j >= search_off and m[j] in " \t\n":
                    j -= 1
                if j >= search_off and m[j] in ":<,|&=" and not (m[j] == "=" and m[j + 1:i].strip() == ">"):
                    if m[j] == "=" and m[i - 1:i] != "=":
                        pass
                    close = self.match.get(i)
                    if close is None:
                        return n, n, False
                    i = close + 1
                    continue
                close = self.match.get(i, n - 1)
                return i, close, True
            elif c == ";" and depth == 0:
                return i, i, False
            elif c == "\n" and depth == 0 and stop_newline:
                return i, i, False
            i += 1
        return n, n, False

    def stmt_end(self, off: int) -> int:
        m, n = self.m, len(self.m)
        depth, i = 0, off
        while i < n:
            c = m[i]
            if c in "([{":
                depth += 1
            elif c in ")]}":
                depth = max(0, depth - 1)
            elif c == ";" and depth == 0:
                return i
            elif c == "\n" and depth == 0:
                before = m[off:i].rstrip()
                nxt = m[i:].lstrip()
                if before and before[-1] in "=|&(,<+-*/?:" or nxt[:1] in ("|", "&", "?", ".", ":") and nxt[:2] != "//":
                    i += 1
                    continue
                return i
            i += 1
        return n

    def sig_text(self, start_off: int, end_off: int, col: int) -> str:
        return _dedent_continuation(self.raw[start_off:end_off], col).rstrip().rstrip(";").rstrip()

    def doc_above(self, line: int) -> Optional[str]:
        """Comment block directly above 0-based ``line`` (raw lines; `//`, `///`, `/* */`)."""
        j = line - 1
        while j >= 0 and self.rlines[j].strip().startswith("#[") and self.lang == "rust":
            j -= 1
        got: list[str] = []
        if j >= 0 and self.rlines[j].strip().endswith("*/"):
            k = j
            while k >= 0 and "/*" not in self.rlines[k]:
                k -= 1
            if k >= 0:
                got.append("\n".join(self.rlines[k:j + 1]).strip())
        else:
            hashes = ("#",) if self.lang in ("ruby", "php") else ()
            while j >= 0 and (self.rlines[j].strip().startswith("//") or
                              (hashes and self.rlines[j].strip().startswith(hashes) and
                               not self.rlines[j].strip().startswith("#["))):
                got.append(self.rlines[j].strip())
                j -= 1
            got.reverse()
        return _clean_comment_block(got, self.lang == "csharp") if got else None

    def lead_annotations(self, line: int, lo: int) -> int:
        j = line
        while j - 1 >= lo and self.mlines[j - 1].strip().startswith("@") and \
                not self.mlines[j - 1].strip().startswith("@interface"):
            j -= 1
        return j

    # -- python ---------------------------------------------------------------------------
    _PY_DEF = re.compile(r"^(\s*)(?:async\s+)?(def|class)\s+([A-Za-z_]\w*)")
    _PY_CONST = re.compile(r"^([A-Z][A-Z0-9_]*)\s*(?::[^=\n]+)?=(?!=)")

    def scan_python(self) -> None:
        ml, rl = self.mlines, self.rlines
        n = len(ml)
        stack: list[tuple[int, int]] = []  # (indent, def idx)
        pending: Optional[int] = None
        i = 0
        while i < n:
            line = ml[i]
            s = line.strip()
            if not s:
                i += 1
                continue
            indent = len(line) - len(line.lstrip())
            if s.startswith("@") and re.match(r"@\s*[\w.]", s):
                if pending is None:
                    pending = i
                # skip multi-line decorator args
                depth = line.count("(") - line.count(")")
                while depth > 0 and i + 1 < n:
                    i += 1
                    depth += ml[i].count("(") - ml[i].count(")")
                i += 1
                continue
            m = self._PY_DEF.match(line)
            while stack and indent <= stack[-1][0] and (m or indent <= stack[-1][0]):
                stack.pop()
            if m:
                kind_kw, name = m.group(2), m.group(3)
                parent = stack[-1][1] if stack else None
                hdr_start = i
                start_line = pending if pending is not None else i
                pending = None
                # header end: first ':' at depth 0 after the name
                off = self.starts[i] + m.end()
                depth, k, colon = 0, off, None
                while k < len(self.m):
                    c = self.m[k]
                    if c in "([{":
                        depth += 1
                    elif c in ")]}":
                        depth = max(0, depth - 1)
                    elif c == ":" and depth == 0:
                        colon = k
                        break
                    k += 1
                if colon is None:
                    i += 1
                    continue
                hdr_end_line = self.line_of(colon)
                sig_start = self.starts[start_line] + min(indent, len(rl[start_line]) - len(rl[start_line].lstrip())) \
                    if start_line == hdr_start else self.starts[start_line]
                sig = self.sig_text(self.starts[start_line] + (len(rl[start_line]) - len(rl[start_line].lstrip())),
                                    colon + 1, indent)
                # body end
                after = self.m[colon + 1:self.starts[hdr_end_line] + len(ml[hdr_end_line])]
                end_line = hdr_end_line
                if not after.strip():
                    j = hdr_end_line + 1
                    last = hdr_end_line
                    while j < n:
                        t = ml[j]
                        if t.strip():
                            if len(t) - len(t.lstrip()) <= indent:
                                break
                            last = j
                        j += 1
                    end_line = last
                kind = "class" if kind_kw == "class" else ("method" if parent is not None and
                                                           self.defs[parent].kind == "class" else "function")
                doc = self.py_doc(hdr_end_line, colon + 1, end_line)
                idx = self.add(kind, name, start_line, end_line, sig, doc, parent,
                               name_off=self.starts[i] + m.start(3))
                stack.append((indent, idx))
                i = hdr_start + 1
                continue
            pending = None
            if indent == 0:
                cm = self._PY_CONST.match(line)
                if cm:
                    t = rl[i].strip()
                    e = self.stmt_end_py(i)
                    self.add("const", cm.group(1), i, e, t if len(t) <= 200 else t[:200], None, None,
                             name_off=self.starts[i] + cm.start(1))
                    i = e + 1
                    continue
            i += 1

    def stmt_end_py(self, i: int) -> int:
        depth = 0
        j = i
        while j < len(self.mlines):
            ln = self.mlines[j]
            depth += sum(ln.count(c) for c in "([{") - sum(ln.count(c) for c in ")]}")
            if depth <= 0 and not ln.rstrip().endswith("\\"):
                return j
            j += 1
        return len(self.mlines) - 1

    def py_doc(self, hdr_line: int, colon_off: int, end_line: int) -> Optional[str]:
        # raw text right after the header colon
        rest_start = colon_off
        text = self.raw[rest_start:self.starts[end_line] + len(self.rlines[end_line])]
        m = re.match(r'\s*((?:[rRuUbB]{0,2})(?:"""|\'\'\'))', text)
        if m:
            q = m.group(1)[-3:]
            body_start = m.start(1)
            close = text.find(q, m.end(1))
            if close < 0:
                return None
            return _py_string_value(text[body_start:close + 3])
        m = re.match(r'\s*((?:[rRuUbB]{0,2})(?:"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'))\s*(?:\n|$|;)', text)
        if m:
            return _py_string_value(m.group(1))
        return None

    # -- js / ts ----------------------------------------------------------------------------
    _JS_PREFIX = r"^\s*(?:export\s+(?:default\s+)?)?(?:declare\s+)?"
    _JS_FUNC = re.compile(_JS_PREFIX + r"(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)")
    _JS_CLASS = re.compile(_JS_PREFIX + r"(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")
    _JS_IFACE = re.compile(_JS_PREFIX + r"interface\s+([A-Za-z_$][\w$]*)")
    _JS_ENUM = re.compile(_JS_PREFIX + r"(?:const\s+)?enum\s+([A-Za-z_$][\w$]*)")
    _JS_TYPE = re.compile(_JS_PREFIX + r"type\s+([A-Za-z_$][\w$]*)\s*(?:<[^=\n]*>)?\s*=")
    _JS_NS = re.compile(_JS_PREFIX + r"(?:namespace|module)\s+([A-Za-z_$][\w$.]*)\s*\{")
    _JS_VAR = re.compile(_JS_PREFIX + r"(const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=\n]+)?=(?!=)")
    _JS_METHOD = re.compile(r"^\s*(?:(?:public|private|protected|static|async|readonly|override|abstract|get|set|"
                            r"declare|accessor)\s+)*\*?\s*(#?[A-Za-z_$][\w$]*)\s*(?:<[^>\n]*>)?\s*\(")
    _CTRL = frozenset({"if", "for", "while", "switch", "catch", "function", "return", "with", "else", "do", "try",
                       "new", "await", "typeof", "super", "import", "export", "throw", "delete", "void", "yield"})

    def scan_js(self, lo: int, hi: int, parent: Optional[int], in_class: bool) -> None:
        ml = self.mlines
        i = lo
        while i < hi:
            line = ml[i]
            if not line.strip():
                i += 1
                continue
            off = self.starts[i]
            adv = self.js_try(i, line, off, parent, in_class)
            i = adv if adv > i else i + 1

    def js_try(self, i: int, line: str, off: int, parent, in_class) -> int:
        """Try to match a declaration at line i; return the next line index to scan (or i)."""
        rl = self.rlines
        indent = len(line) - len(line.lstrip())
        start_i = self.lead_annotations(i, 0) if in_class or True else i
        col = indent

        def done(kind, name, name_m_start, sig_off, end_off, sig_end, descend=None):
            end_l = self.line_of(end_off)
            doc = self.doc_above(start_i)
            idx = self.add(kind, name, start_i, end_l, self.sig_text(sig_off, sig_end, col), doc, parent,
                           name_off=off + name_m_start)
            if descend:
                descend(idx, i + 1, end_l)
            return end_l + 1

        hdr_off = self.starts[start_i] + (len(rl[start_i]) - len(rl[start_i].lstrip()))
        if not in_class:
            for rx, kind in ((self._JS_FUNC, "function"), (self._JS_CLASS, "class"), (self._JS_IFACE, "interface"),
                             (self._JS_ENUM, "enum")):
                m = rx.match(line)
                if m:
                    sig_end, end_off, has = self.find_body(off + m.end())
                    if kind == "function" and not has:
                        return i + 1 if False else i
                    if kind in ("class", "interface", "enum") and not has:
                        return i
                    desc = None
                    if kind == "class":
                        desc = lambda idx, a, b: self.scan_js(a, b + 1, idx, True)
                    return done(kind, m.group(1), m.start(1), hdr_off, end_off, sig_end, desc) if has else i
            m = self._JS_TYPE.match(line)
            if m:
                e = self.stmt_end(off + m.end())
                end_l = self.line_of(e)
                sig = _first_line_sig(rl[i])
                self.add("type", m.group(1), start_i, end_l, sig, self.doc_above(start_i), parent,
                         name_off=off + m.start(1))
                return end_l + 1
            m = self._JS_NS.match(line) if self.lang != "javascript" else None
            if m:
                sig_end, end_off, has = self.find_body(off + m.end() - 1)
                if has:
                    return done("module", m.group(1), m.start(1), hdr_off, end_off, sig_end,
                                lambda idx, a, b: self.scan_js(a, b + 1, idx, False) if False else
                                self.scan_js(self.line_of(sig_end) if self.line_of(sig_end) > i else i + 1,
                                             b + 1, idx, False))
            if parent is None or self.defs[parent].kind == "module":
                m = self._JS_VAR.match(line)
                if m:
                    return self.js_var(i, m, off, parent, start_i, hdr_off, col)
            return i
        # inside class body
        m = self._JS_METHOD.match(line)
        if m and m.group(1) not in self._CTRL:
            # find the matching ')' then body
            sig_end, end_off, has = self.find_body(off + m.end() - 1)
            if has:
                return done("method", m.group(1), m.start(1), hdr_off, end_off, sig_end)
        return i

    def js_var(self, i, m, off, parent, start_i, hdr_off, col) -> int:
        kw, name = m.group(1), m.group(2)
        rest_off = off + m.end()
        window = self.m[rest_off:rest_off + 600]
        is_fn = False
        mm = re.match(r"\s*(?:async\s+)?function\b", window)
        if mm:
            is_fn = True
            sig_end, end_off, has = self.find_body(rest_off)
            if not has:
                return i
        else:
            am = re.match(r"\s*(?:async\s+)?(?:\((?:[^()]|\([^()]*\))*\)|[\w$]+)\s*(?::\s*[^=\n]+?)?\s*=>", window,
                          re.S)
            if am:
                is_fn = True
                arrow_end = rest_off + am.end()
                j = arrow_end
                while j < len(self.m) and self.m[j] in " \t\n":
                    j += 1
                if j < len(self.m) and self.m[j] == "{":
                    end_off = self.match.get(j, len(self.m) - 1)
                else:
                    end_off = self.stmt_end(arrow_end)
                sig_end = arrow_end
        if is_fn:
            end_l = self.line_of(end_off)
            self.add("function", name, start_i, end_l, self.sig_text(hdr_off, sig_end, col), self.doc_above(start_i),
                     parent, name_off=off + m.start(2))
            return end_l + 1
        if kw == "const":
            e = self.stmt_end(rest_off)
            end_l = self.line_of(e)
            self.add("const", name, start_i, end_l, _first_line_sig(self.rlines[i]), self.doc_above(start_i), parent,
                     name_off=off + m.start(2))
            return end_l + 1
        return i

    # -- go -----------------------------------------------------------------------------------
    _GO_FUNC = re.compile(r"^func\s+(?:\(([^)]*)\)\s*)?([A-Za-z_]\w*)")
    _GO_TYPE = re.compile(r"^type\s+([A-Za-z_]\w*)(?:\s*\[[^\]]*\])?\s*(=)?\s*(struct|interface)?")
    _GO_CONST = re.compile(r"^const\s+([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*)")

    def scan_go(self) -> None:
        ml, rl = self.mlines, self.rlines
        n = len(ml)
        i = 0
        while i < n:
            line = ml[i]
            off = self.starts[i]
            m = self._GO_FUNC.match(line)
            if m:
                sig_end, end_off, has = self.find_body(off + m.end(), stop_newline=True)
                end_l = self.line_of(end_off)
                recv = None
                if m.group(1):
                    rm = re.search(r"([A-Za-z_]\w*)\s*(?:\[[^\]]*\])?\s*$", m.group(1).strip())
                    recv = rm.group(1) if rm else None
                self.add("method" if m.group(1) is not None else "function", m.group(2), i, end_l,
                         self.sig_text(off, sig_end, 0), self.doc_above(i), None, name_off=off + m.start(2),
                         parent_name=recv)
                i = end_l + 1
                continue
            m = self._GO_TYPE.match(line)
            if m:
                kind = {"struct": "struct", "interface": "interface"}.get(m.group(3) or "", "type")
                if m.group(2):
                    kind = "type"
                if kind == "type":
                    e = self.stmt_end(off + m.end())
                    end_l = self.line_of(e)
                    sig = _first_line_sig(rl[i])
                else:
                    sig_end, end_off, has = self.find_body(off + m.end() - len(m.group(3)))
                    end_l = self.line_of(end_off)
                    sig = self.sig_text(off, sig_end, 0)
                self.add(kind, m.group(1), i, end_l, sig, self.doc_above(i), None, name_off=off + m.start(1))
                i = end_l + 1
                continue
            if re.match(r"^type\s*\($", line.rstrip()):
                j = i + 1
                while j < n and not ml[j].strip().startswith(")"):
                    sm = re.match(r"^\s+([A-Za-z_]\w*)(?:\s*\[[^\]]*\])?\s*(=)?\s*(struct|interface)?", ml[j])
                    if sm and ml[j].startswith(("\t", " ")):
                        kind = {"struct": "struct", "interface": "interface"}.get(sm.group(3) or "", "type")
                        if sm.group(3):
                            sig_end, end_off, has = self.find_body(self.starts[j] + sm.end() - len(sm.group(3)))
                            end_l = self.line_of(end_off)
                            sig = "type " + self.sig_text(self.starts[j] + len(ml[j]) - len(ml[j].lstrip()),
                                                          sig_end, 0)
                        else:
                            end_l = j
                            sig = "type " + rl[j].strip()
                        self.add(kind, sm.group(1), j, end_l, sig, self.doc_above(j), None,
                                 name_off=self.starts[j] + sm.start(1))
                        j = end_l
                    j += 1
                i = j + 1
                continue
            m = self._GO_CONST.match(line)
            if m:
                e = self.stmt_end(off + m.end())
                end_l = self.line_of(e)
                for nm in re.split(r"\s*,\s*", m.group(1)):
                    self.add("const", nm, i, end_l, _first_line_sig(rl[i]), self.doc_above(i), None,
                             name_off=off + m.start(1))
                i = end_l + 1
                continue
            if re.match(r"^const\s*\($", line.rstrip()):
                j = i + 1
                while j < n and not ml[j].strip().startswith(")"):
                    cm = re.match(r"^\s+([A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*)\b", ml[j])
                    if cm and ml[j][:1] in "\t ":
                        for nm in re.split(r"\s*,\s*", cm.group(1)):
                            self.add("const", nm, j, j, "const " + rl[j].strip(), self.doc_above(j), None,
                                     name_off=self.starts[j] + cm.start(1))
                    j += 1
                i = j + 1
                continue
            i += 1

    # -- rust ------------------------------------------------------------------------------------
    _RS_VIS = r"(?:pub(?:\([^)]*\))?\s+)?"
    _RS_FN = re.compile(r"^(\s*)" + _RS_VIS + r"(?:(?:default|async|unsafe|const|extern(?:\s+\"[^\"]*\")?)\s+)*fn\s+"
                        r"([A-Za-z_]\w*)")
    _RS_ITEM = re.compile(r"^(\s*)" + _RS_VIS + r"(?:unsafe\s+)?(struct|enum|trait|union|type)\s+([A-Za-z_]\w*)")
    _RS_CONST = re.compile(r"^(\s*)" + _RS_VIS + r"(?:const|static)\s+(?:mut\s+)?([A-Za-z_]\w*)\s*:")
    _RS_MOD = re.compile(r"^(\s*)" + _RS_VIS + r"mod\s+([A-Za-z_]\w*)\s*([{;])")
    _RS_IMPL = re.compile(r"^(\s*)(?:unsafe\s+)?impl\b")

    def scan_rust(self, lo: int, hi: int, parent, impl_type, scope) -> None:
        ml, rl = self.mlines, self.rlines
        i = lo
        while i < hi:
            line = ml[i]
            off = self.starts[i]
            ind = len(line) - len(line.lstrip())
            m = self._RS_FN.match(line)
            if m:
                sig_end, end_off, has = self.find_body(off + m.end())
                end_l = self.line_of(end_off)
                in_ctx = impl_type is not None or (parent is not None and self.defs[parent].kind == "interface")
                self.add("method" if in_ctx else "function", m.group(2), i, end_l, self.sig_text(off + ind, sig_end, ind),
                         self.doc_above(i), parent, name_off=off + m.start(2), parent_name=impl_type,
                         parent_scope=scope if impl_type else None)
                i = end_l + 1
                continue
            m = self._RS_ITEM.match(line)
            if m:
                kw = m.group(2)
                kind = {"struct": "struct", "union": "struct", "enum": "enum", "trait": "interface",
                        "type": "type"}[kw]
                if kind == "type":
                    e = self.stmt_end(off + m.end())
                    end_l = self.line_of(e)
                    sig = _first_line_sig(rl[i])
                    self.add(kind, m.group(3), i, end_l, sig, self.doc_above(i), parent,
                             name_off=off + m.start(3))
                    i = end_l + 1
                    continue
                sig_end, end_off, has = self.find_body(off + m.end())
                end_l = self.line_of(end_off)
                sig = self.sig_text(off + ind, sig_end, ind)
                idx = self.add(kind, m.group(3), i, end_l, sig, self.doc_above(i), parent,
                               name_off=off + m.start(3))
                if kind == "interface" and has:
                    self.scan_rust(i + 1 if self.line_of(sig_end) <= i else self.line_of(sig_end) + 1,
                                   end_l + 1, idx, None, None)
                i = end_l + 1
                continue
            m = self._RS_CONST.match(line)
            if m:
                e = self.stmt_end(off + m.end())
                end_l = self.line_of(e)
                self.add("const", m.group(2), i, end_l, _first_line_sig(rl[i]), self.doc_above(i), parent,
                         name_off=off + m.start(2))
                i = end_l + 1
                continue
            m = self._RS_MOD.match(line)
            if m:
                if m.group(3) == "{":
                    sig_end, end_off, has = self.find_body(off + m.end() - 1)
                    end_l = self.line_of(end_off)
                    idx = self.add("module", m.group(2), i, end_l, self.sig_text(off + ind, sig_end, ind),
                                   self.doc_above(i), parent, name_off=off + m.start(2))
                    self.scan_rust(i + 1, end_l + 1, idx, None, None)
                    i = end_l + 1
                    continue
                i += 1
                continue
            m = self._RS_IMPL.match(line)
            if m:
                sig_end, end_off, has = self.find_body(off + m.end())
                if has:
                    header = self.m[off + m.end():sig_end]
                    header = re.sub(r"^\s*", "", header)
                    if header.startswith("<"):
                        d, k = 0, 0
                        for k, ch in enumerate(header):
                            d += (ch == "<") - (ch == ">")
                            if d == 0:
                                break
                        header = header[k + 1:]
                    header = header.split(" where ")[0]
                    ty = header.split(" for ")[-1]
                    tname = _rust_type_name(ty)
                    end_l = self.line_of(end_off)
                    body_first = self.line_of(sig_end)
                    self.scan_rust(body_first + 1 if body_first == i else body_first + 1, end_l + 1, None, tname,
                                   parent)
                    i = end_l + 1
                    continue
            i += 1

    # -- java ------------------------------------------------------------------------------------
    _J_MODS = r"(?:(?:public|private|protected|static|final|abstract|sealed|non-sealed|strictfp|synchronized|" \
              r"native|default|transient|volatile)\s+)*"
    _J_TYPE = re.compile(r"^\s*" + _J_MODS + r"(class|interface|enum|record|@interface)\s+([A-Za-z_$][\w$]*)")
    _J_METHOD = re.compile(r"^\s*" + _J_MODS + r"(?:<[^>]+>\s+)?(?:[\w.$<>\[\],?]+(?:\s*<[^>]*>)?(?:\[\])*\s+)?"
                           r"([A-Za-z_$][\w$]*)\s*\(")
    _J_CONST = re.compile(r"^\s*" + _J_MODS + r"[\w.$<>\[\],?]+\s+([A-Za-z_$][\w$]*)\s*(?:=|;)")

    def scan_java(self, lo: int, hi: int, parent: Optional[int]) -> None:
        ml, rl = self.mlines, self.rlines
        i = lo
        in_type = parent is not None
        while i < hi:
            line = ml[i]
            s = line.strip()
            if not s or s.startswith("@") and not s.startswith("@interface") and "(" not in s.split(")")[-1][:0]:
                if not s or re.fullmatch(r"@[\w.]+(?:\(.*\))?", s):
                    i += 1
                    continue
            off = self.starts[i]
            ind = len(line) - len(line.lstrip())
            start_i = self.lead_annotations(i, lo)
            m = self._J_TYPE.match(line)
            if m:
                kind = {"class": "class", "record": "class", "enum": "enum", "interface": "interface",
                        "@interface": "interface"}[m.group(1)]
                sig_end, end_off, has = self.find_body(off + m.end())
                end_l = self.line_of(end_off)
                hs = self.starts[start_i] + len(rl[start_i]) - len(rl[start_i].lstrip())
                idx = self.add(kind, m.group(2), start_i, end_l, self.sig_text(hs, sig_end, ind),
                               self.doc_above(start_i), parent, name_off=off + m.start(2))
                if has:
                    self.scan_java(self.line_of(sig_end) + 1, end_l + 1, idx)
                i = end_l + 1
                continue
            if in_type and re.match(r"^\s*(?:static\s*)?\{", line):
                close = self.match.get(off + line.index("{"))
                i = self.line_of(close) + 1 if close else i + 1
                continue
            if in_type:
                m = self._J_METHOD.match(line)
                if m and m.group(1) not in self._CTRL and m.group(1) not in ("this", "super"):
                    sig_end, end_off, has = self.find_body(off + m.end() - 1)
                    # require either a body or `;` right after the parameter list
                    if has or self.m[sig_end:sig_end + 1] == ";":
                        end_l = self.line_of(end_off)
                        hs = self.starts[start_i] + len(rl[start_i]) - len(rl[start_i].lstrip())
                        self.add("method", m.group(1), start_i, end_l, self.sig_text(hs, sig_end, ind),
                                 self.doc_above(start_i), parent, name_off=off + m.start(1))
                        i = end_l + 1
                        continue
                m = self._J_CONST.match(line)
                if m and "(" not in line.split("=")[0]:
                    is_const = ("static" in line.split("=")[0] and "final" in line.split("=")[0]) or \
                        self.defs[parent].kind == "interface"
                    e = self.stmt_end(off + m.end() - 1)
                    end_l = self.line_of(e)
                    if is_const:
                        hs = self.starts[start_i] + len(rl[start_i]) - len(rl[start_i].lstrip())
                        self.add("const", m.group(1), start_i, end_l, _first_line_sig(rl[i]),
                                 self.doc_above(start_i), parent, name_off=off + m.start(1))
                    i = end_l + 1
                    continue
            i += 1

    # ================================================================== OZ-016 new languages
    def hdr_end(self, off: int, nl: bool = False, eq: bool = False, arrow: bool = False):
        """Scan a declaration header from masked offset ``off``.  Returns ``(sig_end, end_off, has_body)``.
        ``nl``: a newline at depth 0 ends the header unless the next line continues it (kotlin/swift);
        ``eq``: a lone ``=`` starts an expression body (kotlin); ``arrow``: ``=>`` does (c#)."""
        m, n = self.m, len(self.m)
        depth, i = 0, off
        while i < n:
            c = m[i]
            if c in "([":
                depth += 1
            elif c in ")]":
                depth = max(0, depth - 1)
            elif depth == 0:
                if c == "{":
                    return i, self.match.get(i, n - 1), True
                if c == ";":
                    return i, i, False
                if c == "=":
                    nxt, prv = m[i + 1:i + 2], m[i - 1:i]
                    if nxt == ">" and arrow:
                        return i, self.expr_end(i + 2), True
                    if eq and nxt != "=" and prv not in ("=", "!", "<", ">"):
                        return i, self.expr_end(i + 1), True
                elif c == "\n" and nl:
                    j = i + 1
                    while j < n and m[j] in " \t\n":
                        j += 1
                    if m[j:j + 1] in ("{", "=", ":", ",", ".", "&", "|", "?") or m.startswith(
                            ("->", "where", "throws", "rethrows", "async"), j):
                        i += 1
                        continue
                    return i, i, False
            i += 1
        return n, n, False

    def expr_end(self, off: int) -> int:
        m, n = self.m, len(self.m)
        j = off
        while j < n and m[j] in " \t\n":
            j += 1
        return self.stmt_end(j)

    _ATTR_RX = {
        "csharp": re.compile(r"^\[.*\]$"), "php": re.compile(r"^#\[.*\]$"),
        "kotlin": re.compile(r"^(?:@[\w.:]+(?:\([^()]*\))?\s*)+$"),
        "swift": re.compile(r"^(?:@[\w.:]+(?:\([^()]*\))?\s*)+$"),
    }

    def lead_attrs(self, line: int, lo: int) -> int:
        rx = self._ATTR_RX.get(self.lang)
        j = line
        while rx is not None and j - 1 >= lo and rx.match(self.mlines[j - 1].strip()):
            j -= 1
        return j

    def indent_of(self, ln: int) -> int:
        c = self._from.get(ln)
        if c is not None:
            rest = self.rlines[ln][c:]
            return c + len(rest) - len(rest.lstrip())
        return len(self.rlines[ln]) - len(self.rlines[ln].lstrip())

    def lv(self, i: int) -> str:
        """Masked line ``i`` (when a container body starts mid-line, the part before it is blanked)."""
        c = self._from.get(i)
        return self.mlines[i] if c is None else " " * c + self.mlines[i][c:]

    def body_lo(self, sig_end: int) -> int:
        """First line to scan inside a ``{`` body that opens at masked offset ``sig_end``."""
        ln = self.line_of(sig_end)
        col = sig_end + 1 - self.starts[ln]
        if self.mlines[ln][col:].strip():
            self._from[ln] = col
            return ln
        return ln + 1

    def emit(self, kind, name, si, sig_end, end_off, parent, name_off, sig=None, parent_name=None,
             parent_scope=None, start_off=None):
        """Add a definition whose header starts on line ``si``; returns ``(idx, end_line0)``."""
        end_l = self.line_of(end_off)
        hs = start_off if start_off is not None else self.starts[si] + self.indent_of(si)
        col = hs - self.starts[si]
        if sig is None:
            sig = self.sig_text(hs, sig_end, col)
        idx = self.add(kind, name, si, end_l, sig, self.doc_above(si), parent, name_off=name_off,
                       parent_name=parent_name, parent_scope=parent_scope)
        return idx, end_l

    def skip_block_from(self, i: int, off: int, line: str) -> int:
        """Skip an unrecognised construct that opens a brace on this (or the next) line."""
        j = line.find("{")
        if j >= 0:
            close = self.match.get(off + j)
            if close:
                return self.line_of(close) + 1
        elif line.strip() == "{":
            close = self.match.get(off + line.index("{"))
            if close:
                return self.line_of(close) + 1
        return i + 1

    _GEN = r"<(?:[^<>]|<(?:[^<>]|<[^<>]*>)*>)*>"
    _TY = r"(?:[\w.:]+(?:\s*" + _GEN + r")?|\([^()]*\))(?:\s*\[[\s,]*\])*[?*&]*"

    # -- c# ---------------------------------------------------------------------------------------
    _CS_MODS = (r"(?:(?:public|private|protected|internal|static|readonly|sealed|abstract|virtual|override|partial|"
                r"new|extern|unsafe|async|const|volatile|required|file|ref|fixed)\s+)*")
    _CS_NS = re.compile(r"^\s*namespace\s+([\w.]+)")
    _CS_TYPE = re.compile(r"^\s*" + _CS_MODS + r"(class|struct|interface|enum|record(?:\s+(?:class|struct))?)\s+"
                          r"([A-Za-z_]\w*)")
    _CS_DELEGATE = re.compile(r"^\s*" + _CS_MODS + r"delegate\s+[^()=;]*?\b([A-Za-z_]\w*)\s*(?:" + _GEN + r")?\s*\(")
    _CS_METHOD = re.compile(r"^\s*" + _CS_MODS + r"(?:(" + _TY + r")\s+)?(~?[A-Za-z_]\w*)\s*(?:" + _GEN + r")?\s*\(")
    _CS_FIELD = re.compile(r"^\s*((?:(?:public|private|protected|internal|static|readonly|const|new|volatile|"
                           r"unsafe|required|file)\s+)*)" + _TY + r"\s+([A-Za-z_]\w*)\s*(?:=|;|,)")
    _CS_NOT_TYPE = frozenset({"return", "new", "throw", "await", "yield", "else", "case", "goto", "using", "var",
                              "delegate", "event", "operator", "implicit", "explicit"})

    def scan_cs(self, lo: int, hi: int, parent: Optional[int]) -> None:
        ml, rl = self.mlines, self.rlines
        i = lo
        while i < hi:
            line = self.lv(i)
            if not line.strip():
                i += 1
                continue
            off = self.starts[i]
            si = self.lead_attrs(i, lo)
            in_type = parent is not None and self.defs[parent].kind != "module"
            m = self._CS_NS.match(line) if not in_type else None
            if m:
                sig_end, end_off, has = self.hdr_end(off + m.end())
                if has:
                    idx, end_l = self.emit("module", m.group(1), si, sig_end, end_off, parent, off + m.start(1))
                    self.scan_cs(self.body_lo(sig_end), end_l + 1, idx)
                    i = end_l + 1
                else:
                    last = max(i, max((k for k, t in enumerate(rl) if t.strip()), default=i))
                    idx, _ = self.emit("module", m.group(1), si, sig_end, self.starts[last], parent, off + m.start(1))
                    parent = idx
                    i += 1
                continue
            m = self._CS_TYPE.match(line)
            if m:
                kw = m.group(1)
                kind = {"class": "class", "struct": "struct", "interface": "interface", "enum": "enum"}.get(kw) or \
                    ("struct" if kw.endswith("struct") else "class")
                sig_end, end_off, has = self.hdr_end(off + m.end())
                idx, end_l = self.emit(kind, m.group(2), si, sig_end, end_off, parent, off + m.start(2))
                if has:
                    self.scan_cs(self.body_lo(sig_end), end_l + 1, idx)
                i = end_l + 1
                continue
            m = self._CS_DELEGATE.match(line)
            if m:
                sig_end, end_off, has = self.hdr_end(off + m.end() - 1)
                idx, end_l = self.emit("type", m.group(1), si, sig_end, end_off, parent, off + m.start(1))
                i = end_l + 1
                continue
            if in_type:
                m = self._CS_METHOD.match(line)
                if m and m.group(2) not in self._CTRL and m.group(2) not in _KEYWORDS["csharp"] and \
                        (m.group(1) or "") not in self._CS_NOT_TYPE:
                    sig_end, end_off, has = self.hdr_end(off + m.end() - 1, arrow=True)
                    if has or self.m[sig_end:sig_end + 1] == ";":
                        nm = m.group(2)
                        idx, end_l = self.emit("method", nm, si, sig_end, end_off, parent, off + m.start(2))
                        i = end_l + 1
                        continue
                m = self._CS_FIELD.match(line)
                if m and "(" not in line.split("=")[0]:
                    mods = m.group(1)
                    e = self.stmt_end(off + m.end() - 1)
                    end_l = self.line_of(e)
                    if re.search(r"\bconst\b", mods) or (re.search(r"\bstatic\b", mods) and
                                                         re.search(r"\breadonly\b", mods)):
                        self.add("const", m.group(2), si, end_l, _first_line_sig(rl[i]), self.doc_above(si),
                                 parent, name_off=off + m.start(2))
                    i = end_l + 1
                    continue
            i = self.skip_block_from(i, off, line)

    # -- php --------------------------------------------------------------------------------------
    _PH_MODS = r"(?:(?:public|private|protected|static|abstract|final|readonly|var)\s+)*"
    _PH_NS = re.compile(r"^\s*namespace\s+([\w\\]+)")
    _PH_TYPE = re.compile(r"^\s*(?:(?:abstract|final|readonly)\s+)*(class|interface|trait|enum)\s+([A-Za-z_]\w*)")
    _PH_FUNC = re.compile(r"^\s*" + _PH_MODS + r"function\s+&?\s*([A-Za-z_]\w*)\s*\(")
    _PH_CONST = re.compile(r"^\s*(?:(?:public|private|protected|final)\s+)*const\s+(?:[\w?\\|]+\s+)?([A-Za-z_]\w*)\s*=")

    def scan_php(self, lo: int, hi: int, parent: Optional[int]) -> None:
        ml, rl = self.mlines, self.rlines
        i = lo
        while i < hi:
            line = self.lv(i)
            if not line.strip():
                i += 1
                continue
            off = self.starts[i]
            si = self.lead_attrs(i, lo)
            m = self._PH_NS.match(line)
            if m and (parent is None or self.defs[parent].kind == "module"):
                sig_end, end_off, has = self.hdr_end(off + m.end())
                if has:
                    idx, end_l = self.emit("module", m.group(1), si, sig_end, end_off, parent, off + m.start(1))
                    self.scan_php(self.body_lo(sig_end), end_l + 1, idx)
                    i = end_l + 1
                else:
                    i += 1
                continue
            m = self._PH_TYPE.match(line)
            if m:
                kind = {"class": "class", "interface": "interface", "trait": "module", "enum": "enum"}[m.group(1)]
                sig_end, end_off, has = self.hdr_end(off + m.end())
                idx, end_l = self.emit(kind, m.group(2), si, sig_end, end_off, parent, off + m.start(2))
                if has:
                    self.scan_php(self.body_lo(sig_end), end_l + 1, idx)
                i = end_l + 1
                continue
            m = self._PH_FUNC.match(line)
            if m:
                sig_end, end_off, has = self.hdr_end(off + m.end() - 1)
                if has or self.m[sig_end:sig_end + 1] == ";":
                    in_type = parent is not None and not self.defs[parent].sig.lstrip().startswith("namespace")
                    idx, end_l = self.emit("method" if in_type else "function", m.group(1), si, sig_end, end_off,
                                           parent, off + m.start(1))
                    i = end_l + 1
                    continue
            m = self._PH_CONST.match(line)
            if m:
                e = self.stmt_end(off + m.end() - 1)
                end_l = self.line_of(e)
                for nm, nstart in self.php_const_names(off + m.start(1), e):
                    self.add("const", nm, si, end_l, _first_line_sig(rl[i]), self.doc_above(si), parent,
                             name_off=nstart)
                i = end_l + 1
                continue
            i = self.skip_block_from(i, off, line)

    def php_const_names(self, start: int, end: int):
        """``const A = 1, B = 2;`` -> [(A, off), (B, off)] (top-level commas only)."""
        text = self.m[start:end + 1]
        out, depth, seg_start = [], 0, 0
        pieces = []
        for k, ch in enumerate(text):
            if ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth -= 1
            elif ch == "," and depth == 0:
                pieces.append((seg_start, k))
                seg_start = k + 1
        pieces.append((seg_start, len(text)))
        for a, b in pieces:
            mm = re.match(r"\s*([A-Za-z_]\w*)\s*=", text[a:b])
            if mm:
                out.append((mm.group(1), start + a + mm.start(1)))
        return out

    # -- kotlin -----------------------------------------------------------------------------------
    _KT_MODS = (r"(?:(?:public|private|protected|internal|open|abstract|final|sealed|data|inner|enum|annotation|"
                r"value|override|inline|noinline|suspend|tailrec|operator|infix|external|const|lateinit|expect|"
                r"actual|vararg|fun(?=\s+interface\b)|@[\w.:]+(?:\([^()]*\))?)\s+)*")
    _KT_TYPE = re.compile(r"^\s*(" + _KT_MODS + r")(class|interface|object)\s+([A-Za-z_]\w*)")
    _KT_COMP = re.compile(r"^\s*" + _KT_MODS + r"companion\s+object\b(?:\s+([A-Za-z_]\w*))?")
    _KT_FUN = re.compile(r"^\s*" + _KT_MODS + r"fun\s+(?:" + _GEN + r"\s*)?(?:[\w<>?,\s]+?\.)?([A-Za-z_]\w*)\s*\(")
    _KT_PROP = re.compile(r"^\s*(" + _KT_MODS + r")(?:val|var)\s+([A-Za-z_]\w*)\b")
    _KT_ALIAS = re.compile(r"^\s*(?:(?:public|private|internal|protected|actual|expect)\s+)*typealias\s+([A-Za-z_]\w*)")

    def scan_kt(self, lo: int, hi: int, parent: Optional[int]) -> None:
        ml, rl = self.mlines, self.rlines
        i = lo
        while i < hi:
            line = self.lv(i)
            if not line.strip() or line.lstrip().startswith(("package ", "import ")):
                i += 1
                continue
            off = self.starts[i]
            si = self.lead_attrs(i, lo)
            m = self._KT_COMP.match(line)
            if m:
                sig_end, end_off, has = self.hdr_end(off + m.end(), nl=True)
                idx, end_l = self.emit("class", m.group(1) or "Companion", si, sig_end, end_off, parent,
                                       off + m.start(1) if m.group(1) else None)
                if has:
                    self.scan_kt(self.body_lo(sig_end), end_l + 1, idx)
                i = end_l + 1
                continue
            m = self._KT_TYPE.match(line)
            if m:
                kw = m.group(2)
                kind = "interface" if kw == "interface" else ("enum" if re.search(r"\benum\b", m.group(1)) else "class")
                sig_end, end_off, has = self.hdr_end(off + m.end(), nl=True)
                idx, end_l = self.emit(kind, m.group(3), si, sig_end, end_off, parent, off + m.start(3))
                if has:
                    self.scan_kt(self.body_lo(sig_end), end_l + 1, idx)
                i = end_l + 1
                continue
            m = self._KT_FUN.match(line)
            if m:
                sig_end, end_off, has = self.hdr_end(off + m.end() - 1, nl=True, eq=True)
                in_type = parent is not None and self.defs[parent].kind in ("class", "interface", "enum")
                idx, end_l = self.emit("method" if in_type else "function", m.group(1), si, sig_end, end_off,
                                       parent, off + m.start(1))
                i = end_l + 1
                continue
            m = self._KT_ALIAS.match(line)
            if m:
                e = self.stmt_end(off + m.end())
                end_l = self.line_of(e)
                self.add("type", m.group(1), si, end_l, _first_line_sig(rl[i]), self.doc_above(si), parent,
                         name_off=off + m.start(1))
                i = end_l + 1
                continue
            m = self._KT_PROP.match(line)
            if m:
                e = self.stmt_end(off + m.end())
                end_l = self.line_of(e)
                if re.search(r"\bconst\b", m.group(1)):
                    self.add("const", m.group(2), si, end_l, _first_line_sig(rl[i]), self.doc_above(si), parent,
                             name_off=off + m.start(2))
                i = end_l + 1
                continue
            i = self.skip_block_from(i, off, line)

    # -- swift ------------------------------------------------------------------------------------
    _SW_MODS = (r"(?:(?:public|private|fileprivate|internal|open|package|final|static|class|override|mutating|"
                r"nonmutating|lazy|required|convenience|indirect|dynamic|optional|weak|unowned|prefix|postfix|"
                r"infix|nonisolated|distributed|@\w+(?:\([^()]*\))?)\s+)*")
    _SW_TYPE = re.compile(r"^\s*" + _SW_MODS + r"(class|struct|enum|protocol|extension|actor)\s+"
                          r"(?!(?:func|var|let|init|subscript|deinit)\b)([A-Za-z_][\w.]*)")
    _SW_FUNC = re.compile(r"^\s*" + _SW_MODS + r"func\s+([A-Za-z_]\w*)")
    _SW_INIT = re.compile(r"^\s*" + _SW_MODS + r"init\s*[?!]?\s*(?=[(<])")
    _SW_DEINIT = re.compile(r"^\s*deinit\b")
    _SW_ALIAS = re.compile(r"^\s*" + _SW_MODS + r"typealias\s+([A-Za-z_]\w*)")
    _SW_LET = re.compile(r"^\s*" + _SW_MODS + r"let\s+([A-Za-z_]\w*)\b")

    def scan_swift(self, lo: int, hi: int, parent: Optional[int], impl: Optional[str] = None,
                   scope: Optional[int] = None) -> None:
        ml, rl = self.mlines, self.rlines
        i = lo
        while i < hi:
            line = self.lv(i)
            if not line.strip() or line.lstrip().startswith("import "):
                i += 1
                continue
            off = self.starts[i]
            si = self.lead_attrs(i, lo)
            m = self._SW_TYPE.match(line)
            if m:
                kw = m.group(1)
                sig_end, end_off, has = self.hdr_end(off + m.end(), nl=True)
                if kw == "extension":
                    mm = re.match(r"[A-Za-z_][\w.]*", m.group(2))
                    end_l = self.line_of(end_off)
                    if has and mm:
                        self.scan_swift(self.body_lo(sig_end), end_l + 1, None, mm.group(0), parent)
                    i = end_l + 1
                    continue
                kind = {"struct": "struct", "enum": "enum", "protocol": "interface"}.get(kw, "class")
                idx, end_l = self.emit(kind, m.group(2), si, sig_end, end_off, parent, off + m.start(2))
                if has:
                    self.scan_swift(self.body_lo(sig_end), end_l + 1, idx)
                i = end_l + 1
                continue
            m = self._SW_FUNC.match(line)
            if m:
                sig_end, end_off, has = self.hdr_end(off + m.end(), nl=True)
                idx, end_l = self.emit("method" if (parent is not None or impl) else "function", m.group(1), si,
                                       sig_end, end_off, parent, off + m.start(1), parent_name=impl,
                                       parent_scope=scope if impl else None)
                i = end_l + 1
                continue
            m = self._SW_INIT.match(line) or self._SW_DEINIT.match(line)
            if m:
                nm = "deinit" if self._SW_DEINIT.match(line) else "init"
                sig_end, end_off, has = self.hdr_end(off + m.end(), nl=True)
                idx, end_l = self.emit("method", nm, si, sig_end, end_off, parent, None, parent_name=impl,
                                       parent_scope=scope if impl else None)
                i = end_l + 1
                continue
            m = self._SW_ALIAS.match(line)
            if m:
                e = self.stmt_end(off + m.end())
                end_l = self.line_of(e)
                self.add("type", m.group(1), si, end_l, _first_line_sig(rl[i]), self.doc_above(si), parent,
                         name_off=off + m.start(1), parent_name=impl, parent_scope=scope if impl else None)
                i = end_l + 1
                continue
            m = self._SW_LET.match(line) if parent is None and impl is None else None
            if m:
                e = self.stmt_end(off + m.end())
                end_l = self.line_of(e)
                self.add("const", m.group(1), si, end_l, _first_line_sig(rl[i]), self.doc_above(si), parent,
                         name_off=off + m.start(1))
                i = end_l + 1
                continue
            i = self.skip_block_from(i, off, line)

    # -- c / c++ ----------------------------------------------------------------------------------
    _C_ACCESS = re.compile(r"(?:public|private|protected|signals|slots|Q_SIGNALS|Q_SLOTS)\s*:(?!:)")
    _C_EXTERN = re.compile(r'extern\s*"[^"\n]*"\s*\{')
    _C_TYPE_HDR = re.compile(r"^(typedef\s+)?(?:[A-Za-z_]\w*\s+)*?(class|struct|union|enum)\b(.*)$", re.S)

    def c_stmt(self, i: int, end: int):
        """Scan one C/C++ statement from ``i``.  Returns ``(term_off, kind, close_off)`` where kind is
        ``'body'`` (a ``{...}`` block follows the header at ``term_off``) or ``'semi'``."""
        m = self.m
        depth, k, seen_eq = 0, i, False
        while k < end:
            c = m[k]
            if c in "([":
                depth += 1
            elif c in ")]":
                depth = max(0, depth - 1)
            elif depth == 0:
                if c == ";":
                    return k, "semi", k
                if c == "}":
                    return k, "semi", k - 1
                if c == "=":
                    prv, nxt = m[k - 1:k], m[k + 1:k + 2]
                    if nxt != "=" and prv not in "=!<>" and not re.search(r"operator\s*[^\s\w()]*$", m[i:k]):
                        seen_eq = True
                elif c == "{":
                    close = self.match.get(k, end - 1)
                    if seen_eq:
                        k = close + 1
                        continue
                    return k, "body", close
            k += 1
        return end, "semi", end

    def scan_c(self, a: int, b: int, parent: Optional[int], in_class: bool = False) -> None:
        m, rl = self.m, self.rlines
        cpp = self.lang == "cpp"
        i = a
        while i < b:
            while i < b and m[i] in " \t\r\n":
                i += 1
            if i >= b:
                break
            c = m[i]
            if c == "#":
                i = self.c_preproc(i, parent)
                continue
            if c in ";}":
                i += 1
                continue
            if c == "{":
                close = self.match.get(i)
                i = close + 1 if close else i + 1
                continue
            am = self._C_ACCESS.match(m, i)
            if am and in_class:
                i = am.end()
                continue
            em = self._C_EXTERN.match(m, i)
            if em:
                close = self.match.get(em.end() - 1, b)
                self.scan_c(em.end(), close, parent, in_class)
                i = close + 1
                continue
            start = i
            tm = re.compile(r"template\s*<").match(m, i) if cpp else None
            if tm:
                depth, k = 1, tm.end()
                while k < b and depth:
                    depth += (m[k] == "<") - (m[k] == ">")
                    k += 1
                i = k
                while i < b and m[i] in " \t\r\n":
                    i += 1
                if i >= b:
                    break
            term, kind, close = self.c_stmt(i, b)
            hdr = m[i:term]
            h0 = _c_decl_text(hdr)
            hstrip = h0.strip()
            nxt = (close + 1) if kind == "body" else (term + 1)
            sl = self.line_of(start)
            scol = start - self.starts[sl]
            if kind == "body":
                nm = re.match(r"namespace\b\s*([\w:]*)\s*$", hstrip) if cpp else None
                if nm:
                    if not nm.group(1):
                        self.scan_c(term + 1, close, parent, False)
                    else:
                        idx, end_l = self.emit("module", nm.group(1), sl, term, close, parent,
                                               m.find(nm.group(1), i), start_off=start)
                        self.scan_c(term + 1, close, idx, False)
                    i = nxt
                    continue
                tt = self._C_TYPE_HDR.match(hstrip)
                if tt and "(" not in tt.group(3) and "=" not in tt.group(3):
                    i = self.c_type_stmt(tt, hstrip, start, i, term, close, b, sl, parent, cpp)
                    continue
                if "(" in h0 and not hstrip.startswith(("typedef", "using", "enum")):
                    head = _c_func_head(h0)
                    if head is not None:
                        pre, nametxt, _ = head
                        scope, name = _cxx_name(nametxt)
                        if name and name not in _KEYWORDS["cpp"] and not (not pre.strip() and scope is None
                                                                          and not in_class):
                            qualified = scope is not None and not in_class
                            name_off = self.m.find(name, i, term)
                            self.emit("method" if (in_class or scope is not None) else "function", name, sl,
                                      term, close, None if qualified else parent, name_off,
                                      sig=self.sig_text(start, term, scol),
                                      parent_name=scope if qualified else None,
                                      parent_scope=parent if qualified else None)
                i = nxt
                continue
            # no body
            if hstrip.startswith("typedef"):
                self.c_typedef_stmt(hstrip, h0, start, i, term, sl, parent)
            elif cpp and re.match(r"using\s+([A-Za-z_]\w*)\s*=", hstrip):
                um = re.match(r"using\s+([A-Za-z_]\w*)\s*=", hstrip)
                self.add("type", um.group(1), sl, self.line_of(term), _first_line_sig(self.raw[start:term + 1]),
                         self.doc_above(sl), parent, name_off=m.find(um.group(1), i, term))
            elif "(" in h0 and (in_class or self.header):
                self.c_proto(h0, hstrip, start, i, term, sl, scol, parent, in_class)
            elif not in_class:
                self.c_const(hstrip, h0, start, i, term, sl, parent)
            i = nxt

    def c_type_stmt(self, tt, hstrip, start, i, term, close, b, sl, parent, cpp) -> int:
        m = self.m
        kw = tt.group(2)
        rest = tt.group(3)
        nmm = re.match(r"\s*(?:(?:class|struct)\s+)?([A-Za-z_]\w*)?", rest)
        tag = nmm.group(1) if nmm else None
        if tag in ("final", "alignas"):
            tag = None
        kind = {"struct": "struct", "union": "struct", "class": "class", "enum": "enum"}[kw]
        semi = m.find(";", close + 1, b)
        tail = m[close + 1:semi] if semi >= 0 else ""
        plain_tail = semi >= 0 and re.fullmatch(r"[\s\w*,\[\]&]*", tail) is not None
        if tt.group(1):  # typedef struct {...} Name;
            dn = re.match(r"\s*\**\s*([A-Za-z_]\w*)", tail) if plain_tail else None
            name = tag or (dn.group(1) if dn else None)
            if name and plain_tail:
                head = " ".join(self.raw[start:term].split())
                tl = " ".join(self.raw[close + 1:semi].split())
                sig = f"{head} {{ ... }}" + (f" {tl}" if tl else "")
                noff = m.find(name, i, term) if tag else close + 1 + (dn.start(1) if dn else 0)
                self.add(kind, name, sl, self.line_of(semi), sig, self.doc_above(sl), parent, name_off=noff)
            return (semi + 1) if plain_tail else close + 1
        if tag:
            idx, end_l = self.emit(kind, tag, sl, term, close, parent, m.find(tag, i, term),
                                   sig=self.sig_text(start, term, start - self.starts[sl]))
            if cpp and kind in ("class", "struct"):
                self.scan_c(term + 1, close, idx, True)
        return (semi + 1) if plain_tail else close + 1

    def c_typedef_stmt(self, hstrip, h0, start, i, term, sl, parent) -> None:
        body = re.sub(r"^typedef\s+", "", hstrip)
        fp = re.search(r"\(\s*[*&^]+\s*([A-Za-z_]\w*)", body)
        if fp:
            name = fp.group(1)
        else:
            t2 = re.sub(r"\[[^\]]*\]", "", body)
            first = _split_top(t2)[0] if "," in t2 else t2
            mm = re.search(r"([A-Za-z_]\w*)\s*$", first)
            name = mm.group(1) if mm else None
        if name and name not in _KEYWORDS["cpp"]:
            self.add("type", name, sl, self.line_of(term), _first_line_sig(self.raw[start:term + 1]),
                     self.doc_above(sl), parent, name_off=self.m.rfind(name, i, term + 1))

    def c_proto(self, h0, hstrip, start, i, term, sl, scol, parent, in_class) -> None:
        if hstrip.startswith(("typedef", "using", "friend", "return", "static_assert", "#")):
            return
        head = _c_func_head(h0)
        if head is None:
            return
        pre, nametxt, p = head
        if "=" in pre:
            return
        scope, name = _cxx_name(nametxt)
        if not name or name in _KEYWORDS["cpp"] or name in _PRIMS_C:
            return
        cls = self.defs[parent].name if (in_class and parent is not None) else None
        ctor = in_class and cls is not None and name.lstrip("~") == cls
        if not pre.strip() and not ctor:
            return
        qualified = scope is not None and not in_class
        self.emit("method" if (in_class or scope is not None) else "function", name, sl, term, term,
                  None if qualified else parent, self.m.find(name, i, term),
                  sig=self.sig_text(start, term, scol),
                  parent_name=scope if qualified else None, parent_scope=parent if qualified else None)

    def c_const(self, hstrip, h0, start, i, term, sl, parent) -> None:
        eq = None
        depth = 0
        for k, ch in enumerate(h0):
            if ch in "([":
                depth += 1
            elif ch in ")]":
                depth -= 1
            elif ch == "=" and depth == 0 and h0[k + 1:k + 2] != "=" and h0[k - 1:k] not in "=!<>":
                eq = k
                break
        if eq is None:
            return
        left = h0[:eq]
        if "(" in left or not re.search(r"\b(?:const|constexpr)\b", left):
            return
        left = re.sub(r"\[[^\]]*\]", "", left)
        mm = re.search(r"([A-Za-z_]\w*)\s*$", left)
        if not mm or mm.group(1) in _KEYWORDS["cpp"] or mm.group(1) in _PRIMS_C:
            return
        name = mm.group(1)
        self.add("const", name, sl, self.line_of(term), _first_line_sig(self.raw[i:term + 1]), self.doc_above(sl),
                 parent, name_off=self.m.find(name, i, term))

    def c_preproc(self, i: int, parent: Optional[int]) -> int:
        m = self.m
        n = len(m)
        j = i
        while j < n:
            e = m.find("\n", j)
            if e < 0:
                e = n
            if m[j:e].rstrip().endswith("\\") and e < n:
                j = e + 1
                continue
            j = e
            break
        end = j
        dm = re.compile(r"#[ \t]*define[ \t]+([A-Za-z_]\w*)(\()?").match(m, i)
        if dm and dm.end() <= end:
            fn = dm.group(2) is not None
            value = m[dm.end():end].replace("\\", " ").strip()
            if fn or value:
                if fn:
                    close = m.find(")", dm.end(), end)
                    value = m[close + 1:end].replace("\\", " ").strip() if close >= 0 else ""
                sl = self.line_of(i)
                first = self.rlines[sl].strip().rstrip("\\ \t")
                self.add("function" if fn else "const", dm.group(1), sl, self.line_of(max(i, end - 1)), first,
                         self.doc_above(sl), parent, name_off=dm.start(1))
        return end + 1

    # -- ruby -------------------------------------------------------------------------------------
    _RB_DEF = re.compile(r"^(\s*)(?:(?:private|protected|public|private_class_method|module_function)\s+)?"
                         r"(def)\s+(?:(?:self|[A-Za-z_]\w*)\.)?"
                         r"([A-Za-z_]\w*[?!]?(?:=(?=\())?|\[\]=?|<=>|===?|=~|!=|!~|<<|>>|<=|>=|\*\*|[-+*/%<>~^&|!]@?)")
    _RB_TYPE = re.compile(r"^(\s*)(class|module)\s+(<<\s*self\b|[A-Z][\w:]*)")
    _RB_CONST = re.compile(r"^(\s*)([A-Z]\w*)\s*=(?![=~>])")
    _RB_BLOCK = re.compile(r"^\s*(?:if|unless|while|until|case|begin|for)\b|\bdo\b(?:\s*\|[^|]*\|)?\s*$")

    def rb_end(self, i: int, hi: int) -> int:
        """Line index of the ``end`` matching the construct that opens at line ``i`` (indentation based)."""
        ml = self.mlines
        ind = len(ml[i]) - len(ml[i].lstrip())
        if re.search(r";\s*end\s*$", ml[i]):
            return i
        for j in range(i + 1, hi):
            t = ml[j]
            if not t.strip():
                continue
            tind = len(t) - len(t.lstrip())
            if tind == ind and re.match(r"end\b", t.strip()):
                return j
            if tind < ind:
                return j - 1
        return hi - 1

    def scan_ruby(self, lo: int, hi: int, parent: Optional[int]) -> None:
        ml, rl = self.mlines, self.rlines
        i = lo
        while i < hi:
            line = ml[i]
            if not line.strip() or line.lstrip().startswith("=begin"):
                i += 1
                continue
            off = self.starts[i]
            m = self._RB_TYPE.match(line)
            if m:
                end_l = self.rb_end(i, hi)
                kw, nm = m.group(2), m.group(3)
                if nm.startswith("<<"):
                    self.scan_ruby(i + 1, end_l + 1, parent)
                else:
                    col = m.start(2)
                    idx = self.add("module" if kw == "module" else "class", nm, i, end_l, rl[i][col:].strip(),
                                   self.doc_above(i), parent, name_off=off + m.start(3))
                    self.scan_ruby(i + 1, end_l + 1, idx)
                i = end_l + 1
                continue
            m = self._RB_DEF.match(line)
            if m:
                col = m.start(2)
                sig = rl[i][col:].strip()
                end_l = i
                after = line[m.end():]
                endless = re.match(r"\s*(?:\((?:[^()]|\([^()]*\))*\))?\s*=(?![=~>])", after) is not None
                if endless:
                    end_l = self.line_of(self.stmt_end(off + m.end()))
                elif not re.search(r";\s*end\s*$", line):
                    end_l = self.rb_end(i, hi)
                self.add("method" if parent is not None else "function", m.group(3), i, end_l, sig,
                         self.doc_above(i), parent, name_off=off + m.start(3))
                i = end_l + 1
                continue
            m = self._RB_CONST.match(line)
            if m:
                e = self.stmt_end(off + m.end())
                end_l = self.line_of(e)
                self.add("const", m.group(2), i, end_l, rl[i].strip(), self.doc_above(i), parent,
                         name_off=off + m.start(2))
                i = end_l + 1
                continue
            if self._RB_BLOCK.search(line) and not re.search(r"\bend\s*$", line.strip()):
                i = self.rb_end(i, hi) + 1
                continue
            i += 1

    # -- imports ---------------------------------------------------------------------------------
    def _mark(self, text: str, start: int, end: int) -> None:
        for ln in range(self.line_of(start), self.line_of(max(start, end - 1)) + 1):
            self.import_lines.add(ln)

    def scan_imports(self) -> None:
        lang = self.lang
        if lang == "python":
            for m in re.finditer(r"^[ \t]*import[ \t]+([^\n;]+)", self.m, re.M):
                self._mark(self.m, m.start(), m.end())
                for part in m.group(1).split(","):
                    nm = part.strip().split(" as ")[0].strip()
                    if nm:
                        self.imports.append(_RawImport(nm, (), self.line_of(m.start()) + 1))
            for m in re.finditer(r"^[ \t]*from[ \t]+(\.*[\w.]*)[ \t]+import[ \t]+(\([^)]*\)|[^\n;]+)", self.m, re.M):
                self._mark(self.m, m.start(), m.end())
                body = m.group(2).strip().strip("()")
                names = []
                for part in body.replace("\\", " ").split(","):
                    nm = part.strip().split(" as ")[0].strip()
                    if nm and nm != "*":
                        names.append(nm)
                ln = self.line_of(m.start()) + 1
                self.imports.append(_RawImport(m.group(1), tuple(names), ln))
                for nm in names:
                    self.refs.append(_RawRef(nm, ln, "import"))
        elif lang in _JS_LANGS:
            mc = self.mc
            for m in re.finditer(r"""(?:^|[;\s])import\s+(?:([^'"`;]*?)\s+from\s+)?(['"])([^'"\n]+)\2""", mc):
                self._mark(mc, m.start(), m.end())
                clause = m.group(1) or ""
                names = tuple(re.findall(r"(?:^|[{,\s])([A-Za-z_$][\w$]*)(?:\s+as\s+[A-Za-z_$][\w$]*)?(?=\s*[,}]|\s*$)",
                                         clause.replace("type ", "")))
                ln = self.line_of(m.start(3)) + 1
                self.imports.append(_RawImport(m.group(3), names, ln))
                for nm in names:
                    if not _noise(lang, nm):
                        self.refs.append(_RawRef(nm, ln, "import"))
            for m in re.finditer(r"""\bexport\s+[^'"`;]*?\bfrom\s+(['"])([^'"\n]+)\1""", mc):
                self._mark(mc, m.start(), m.end())
                self.imports.append(_RawImport(m.group(2), (), self.line_of(m.start()) + 1))
            for m in re.finditer(r"""\b(?:require|import)\s*\(\s*(['"`])([^'"`\n]+)\1\s*\)""", mc):
                self.imports.append(_RawImport(m.group(2), (), self.line_of(m.start()) + 1))
        elif lang == "go":
            mc = self.mc
            for m in re.finditer(r"^import\s*\((.*?)\)", mc, re.S | re.M):
                self._mark(mc, m.start(), m.end())
                for pm in re.finditer(r'"([^"\n]+)"|`([^`\n]+)`', m.group(1)):
                    self.imports.append(_RawImport(pm.group(1) or pm.group(2), (),
                                                   self.line_of(m.start(1) + pm.start()) + 1))
            for m in re.finditer(r'^import\s+(?:[\w.]+\s+)?"([^"\n]+)"', mc, re.M):
                self._mark(mc, m.start(), m.end())
                self.imports.append(_RawImport(m.group(1), (), self.line_of(m.start()) + 1))
        elif lang == "rust":
            for m in re.finditer(r"^[ \t]*(?:pub(?:\([^)]*\))?\s+)?use\s+[^;]+;", self.m, re.M):
                self._mark(self.m, m.start(), m.end())
                for p in _rust_expand_use(m.group(0)):
                    self.imports.append(_RawImport(p, (), self.line_of(m.start()) + 1))
            for m in re.finditer(r"^[ \t]*(?:pub(?:\([^)]*\))?\s+)?mod\s+([A-Za-z_]\w*)\s*;", self.m, re.M):
                self._mark(self.m, m.start(), m.end())
                self.imports.append(_RawImport("mod " + m.group(1), (), self.line_of(m.start()) + 1))
        elif lang == "java":
            for m in re.finditer(r"^[ \t]*import\s+(static\s+)?([\w.]+(?:\.\*)?)\s*;", self.m, re.M):
                self._mark(self.m, m.start(), m.end())
                self.imports.append(_RawImport(("static " if m.group(1) else "") + m.group(2), (),
                                               self.line_of(m.start()) + 1))
                last = m.group(2).split(".")[-1]
                if last != "*" and not _noise(lang, last):
                    self.refs.append(_RawRef(last, self.line_of(m.start()) + 1, "import"))
        elif lang in _NEW_LANGS:
            self.scan_imports_new(lang)

    def _imp(self, target: Optional[str], start: int, end: int, ref_last: bool = True) -> None:
        if not target:
            return
        self._mark(self.m, start, end)
        ln = self.line_of(start) + 1
        self.imports.append(_RawImport(target, (), ln))
        last = re.split(r"[.\\]", target.replace("static ", ""))[-1]
        if ref_last and last and last != "*" and not _noise(self.lang, last) and self.lang != "swift":
            self.refs.append(_RawRef(last, ln, "import"))

    def scan_imports_new(self, lang: str) -> None:
        mc = self.mc
        if lang == "csharp":
            for m in re.finditer(r"^[ \t]*(?:global[ \t]+)?using[ \t]+[^;(\n]+;", mc, re.M):
                self._imp(_cs_using(m.group(0)), m.start(), m.end())
        elif lang == "php":
            for m in re.finditer(r"^[ \t]*use[ \t]+(?:function[ \t]+|const[ \t]+)?[^;]*;", mc, re.M):
                ln = self.line_of(m.start())
                depth = self.m.count("{", 0, m.start()) - self.m.count("}", 0, m.start())
                braced_ns = any(d.kind == "module" and d.sig.lstrip().startswith("namespace") and
                                d.start - 1 <= ln <= d.end - 1 for d in self.defs)
                if depth > (1 if braced_ns else 0):
                    continue
                for tgt in _php_uses(m.group(0)):
                    self._imp(tgt, m.start(), m.end())
            for m in _PHP_REQ.finditer(mc):
                self._imp(_php_req(m.group(0)), m.start(), m.end(), False)
        elif lang == "kotlin":
            for m in re.finditer(r"^[ \t]*import[ \t]+([\w.]+\*?)", mc, re.M):
                self._imp(m.group(1), m.start(), m.end())
        elif lang == "swift":
            for m in re.finditer(r"^[ \t]*(?:@\w+[ \t]+)*import[ \t]+[^\n]+", mc, re.M):
                self._imp(_swift_import(m.group(0)), m.start(), m.end())
        elif lang in _C_LANGS:
            for m in re.finditer(r'^[ \t]*#[ \t]*include[ \t]*(?:"([^"\n]+)"|<([^>\n]+)>)', mc, re.M):
                self._imp(m.group(1) or "<" + m.group(2) + ">", m.start(), m.end(), False)
        elif lang == "ruby":
            for m in _RB_REQ.finditer(mc):
                self._imp(_rb_require(m.group(1), m.group(3)), m.start(), m.end(), False)

    # -- references ------------------------------------------------------------------------------
    _IDENT = re.compile(r"(?<![\w$])([A-Za-z_$][\w$]*)")
    _IDENT_NEW = re.compile(r"(?<![\w$@])([A-Za-z_]\w*)")

    def scan_refs(self) -> None:
        lang = self.lang
        ident_rx = self._IDENT_NEW if lang in _NEW_LANGS else self._IDENT
        for ln, line in enumerate(self.mlines):
            if ln in self.import_lines or not line.strip():
                continue
            if lang in ("go", "java", "kotlin") and re.match(r"\s*package\b", line):
                continue
            if lang in _C_LANGS and re.match(r"\s*#\s*(?:include|pragma|ifn?def|endif|else|undef)\b", line):
                continue
            if lang in ("csharp", "php") and re.match(r"\s*namespace\b[^{]*;", line):
                continue
            for m in ident_rx.finditer(line):
                name = m.group(1)
                if (ln, m.start(1)) in self.name_pos or _noise(lang, name):
                    continue
                rest = line[m.end():]
                if not line[:m.start(1)].strip() and re.match(r"\s*(?::[^=\n]+)?:?=(?!=)", rest):
                    continue  # plain binding at statement start
                kind = "call" if re.match(r"\s*(?:<[^<>()]*>\s*)?\(", rest) or \
                    (lang == "rust" and rest.startswith("!")) else "name"
                self.refs.append(_RawRef(name, ln + 1, kind))


def _extract_regex(sf: SourceFile, text: str):
    sc = _RegexScanner(sf, text)
    sc.run()
    return sc.defs, sc.refs, sc.imports


# ============================================================================ common finishing

def _finalize(sf: SourceFile, defs: list[_Def], raw_refs: list[_RawRef],
              raw_imports: list[_RawImport]) -> tuple[FileIndex, list[_RawImport]]:
    path, lang = sf.path, sf.language or ""
    # resolve owner types for go/rust methods
    for d in defs:
        if d.parent_idx is None and d.parent_name:
            for j, c in enumerate(defs):
                if c.name == d.parent_name and c.kind in _TYPE_KINDS and c is not d and \
                        c.parent_idx == d.parent_scope:
                    d.parent_idx = j
                    break
    finals: dict[int, str] = {}
    base_seen: dict[str, int] = {}

    def base_qual(i: int, guard: int = 0) -> str:
        d = defs[i]
        if d.parent_idx is not None and d.parent_idx != i and guard < 50:
            return final_qual(d.parent_idx, guard + 1) + "." + d.name
        if d.parent_name:
            return d.parent_name + "." + d.name
        return d.name

    def final_qual(i: int, guard: int = 0) -> str:
        if i in finals:
            return finals[i]
        q = base_qual(i, guard)
        n = base_seen.get(q, 0) + 1
        base_seen[q] = n
        finals[i] = q if n == 1 else f"{q}#{n}"
        return finals[i]

    order = sorted(range(len(defs)), key=lambda i: (defs[i].start, i))
    # parents before children, in file order
    for i in range(len(defs)):
        final_qual(i)
    symbols: list[Symbol] = []
    for i, d in enumerate(defs):
        qn = finals[i]
        pid = Symbol.make_id(path, finals[d.parent_idx]) if d.parent_idx is not None else None
        symbols.append(Symbol(id=Symbol.make_id(path, qn), name=d.name, qualname=qn, kind=d.kind, path=path,
                              start_line=d.start, end_line=max(d.end, d.start), signature=d.sig,
                              docstring=d.doc, parent=pid))
    symbols.sort(key=lambda s: (s.start_line, -s.end_line))
    # attribute refs: innermost enclosing symbol per line
    nlines = max([s.end_line for s in symbols] + [r.line for r in raw_refs] + [1]) + 2
    owner: list[Optional[str]] = [None] * nlines
    for s in sorted(symbols, key=lambda s: -(s.end_line - s.start_line)):
        for ln in range(s.start_line, s.end_line + 1):
            owner[ln] = s.id
    refs: list[Reference] = []
    seen: set = set()
    for r in sorted(raw_refs, key=lambda r: r.line):
        if r.kind != "import" and _noise(lang, r.name):
            continue
        src = owner[r.line] if r.line < nlines else None
        key = (src, r.name, r.line, r.kind)
        if key in seen:
            continue
        seen.add(key)
        refs.append(Reference(path, src, r.name, r.line, r.kind))
    edges, seen_e = [], set()
    for ri in raw_imports:
        k = ri.target
        if k in seen_e:
            continue
        seen_e.add(k)
        edges.append(ImportEdge(path, ri.target, None))
    return FileIndex(file=sf, symbols=symbols, references=refs, imports=edges), raw_imports


def _pick_backend(language: Optional[str], backend: Optional[str]) -> str:
    want = (backend or os.environ.get("CTXFORGE_BACKEND") or "auto").strip().lower()
    if want in ("regex", "re"):
        return "regex"
    if language in SUPPORTED_LANGUAGES and treesitter_available() and _ts_parser(language) is not None:
        return "treesitter"
    return "regex"


def _parse_raw(sf: SourceFile, backend: Optional[str] = None):
    if sf.language not in SUPPORTED_LANGUAGES:
        return FileIndex(file=sf), []
    try:
        text = sf.read_text()
    except Exception:
        return FileIndex(file=sf), []
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    sf_text_holder = sf
    result = None
    _TLS.root = _TLS.data = None
    if _pick_backend(sf.language, backend) == "treesitter":
        try:
            result = _extract_treesitter(sf_text_holder, text)
        except Exception:
            result = None
            _TLS.root = _TLS.data = None
    if result is None:
        try:
            result = _extract_regex(sf_text_holder, text)
        except Exception:
            return FileIndex(file=sf), []
    defs, refs, imports = result
    try:
        fi, raw = _finalize(sf, defs, refs, imports)
    except Exception:
        return FileIndex(file=sf), []
    try:
        _qualify_file(sf, fi, text, getattr(_TLS, "root", None), getattr(_TLS, "data", None))
    except Exception:
        pass
    _TLS.root = _TLS.data = None
    return fi, raw


def parse_file(sf: SourceFile, backend: Optional[str] = None) -> FileIndex:
    """Parse one file. ``backend``: None/"auto", "treesitter" or "regex"
    (default: env ``CTXFORGE_BACKEND``). Import edges are *unresolved* here."""
    return _parse_raw(sf, backend)[0]


# ============================================================================ import resolution

_JS_EXTS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")
_JS_SWAP = {".js": (".ts", ".tsx"), ".jsx": (".tsx",), ".mjs": (".mts",), ".cjs": (".cts",)}


_SUFFIX_EXTS = (".kt", ".kts", ".php", ".swift", ".rb", ".cs")


class _Resolver:
    def __init__(self, root: str, paths: Iterable[str], indexes: Optional[Mapping[str, FileIndex]] = None):
        self.root = root
        self.paths = set(paths)
        self.suffix: dict[str, dict[str, str]] = {e: {} for e in _SUFFIX_EXTS}   # OZ-016
        self.full_suffix: dict[str, list[str]] = {}       # c/c++ include paths: "a/b.h" -> [paths]
        self.dir_files: dict[str, list[str]] = {}         # directory -> source files (c#/kotlin/swift/php)
        self.dir_by_base: dict[str, list[str]] = {}
        self.ns_files: dict[str, list[str]] = {}          # c# namespace -> files
        self.types: dict[tuple, list[str]] = {}           # (lang, top-level type name) -> files
        self._index_new(indexes)
        self.go_mods: list[tuple[str, str]] = []
        self.go_dirs: dict[str, list[str]] = {}
        self.java_suffix: dict[str, str] = {}
        for p in sorted(self.paths):
            base = posixpath.basename(p)
            if base == "go.mod":
                mod = self._read_gomod(p)
                if mod:
                    self.go_mods.append((posixpath.dirname(p), mod))
            if p.endswith(".go") and not p.endswith("_test.go"):
                self.go_dirs.setdefault(posixpath.dirname(p), []).append(p)
            if p.endswith(".java"):
                parts = p[:-5].split("/")
                for k in range(len(parts)):
                    self.java_suffix.setdefault("/".join(parts[k:]), p)
        if not self.go_mods and os.path.isfile(os.path.join(root, "go.mod")):
            mod = self._read_gomod("go.mod")
            if mod:
                self.go_mods.append(("", mod))
        self.go_mods.sort(key=lambda t: -len(t[1]))

    def _read_gomod(self, rel: str) -> Optional[str]:
        try:
            with open(os.path.join(self.root, rel), "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    m = re.match(r"\s*module\s+(\S+)", line)
                    if m:
                        return m.group(1).strip('"')
        except OSError:
            pass
        return None

    # ---- OZ-016 helpers
    def _index_new(self, indexes: Optional[Mapping[str, FileIndex]]) -> None:
        for p in sorted(self.paths):
            stem, ext = posixpath.splitext(p)
            low = ext.lower()
            if low in self.suffix:
                parts = stem.split("/")
                for k in range(len(parts)):
                    self.suffix[low].setdefault("/".join(parts[k:]), p)
                d = posixpath.dirname(p)
                self.dir_files.setdefault(d, []).append(p)
                if low == ".swift":
                    self.dir_by_base.setdefault(posixpath.basename(d), []).append(d)
            if low in (".h", ".hpp", ".hh", ".hxx", ".c", ".cc", ".cpp", ".cxx"):
                parts = p.split("/")
                for k in range(len(parts)):
                    self.full_suffix.setdefault("/".join(parts[k:]), []).append(p)
        for p, fi in (indexes or {}).items():
            lang = fi.file.language
            if lang not in ("csharp", "kotlin", "php", "swift"):
                continue
            for sy in fi.symbols:
                if sy.kind == "module" and lang == "csharp":
                    lst = self.ns_files.setdefault(sy.qualname, [])
                    if p not in lst:
                        lst.append(p)
                if sy.parent is None and sy.kind in _TYPE_KINDS + ("module",) or \
                        (sy.parent is not None and lang == "csharp" and sy.kind in _TYPE_KINDS and
                         fi.symbols and any(q.id == sy.parent and q.kind == "module" for q in fi.symbols)):
                    lst = self.types.setdefault((lang, sy.name), [])
                    if p not in lst:
                        lst.append(p)

    def _dirs_with_suffix(self, dsuf: str, exts: tuple) -> list[str]:
        out: list[str] = []
        for d in sorted(self.dir_files):
            if d == dsuf or d.endswith("/" + dsuf):
                out += [f for f in self.dir_files[d] if f.lower().endswith(exts)]
        return out

    def csharp(self, src: str, target: str) -> list[str]:
        t = target.replace("static ", "").strip()
        files = [f for f in self.ns_files.get(t, []) if f != src]
        if files:
            return files[:12]
        ns, _, last = t.rpartition(".")
        if ns:
            cand = [f for f in self.ns_files.get(ns, []) if f != src]
            hit = [f for f in cand if posixpath.splitext(posixpath.basename(f))[0] == last] or \
                [f for f in cand if f in self.types.get(("csharp", last), [])]
            if hit:
                return hit[:4]
        parts = t.split(".")
        for k in range(len(parts)):  # path heuristic: Acme.Models -> .../Acme/Models/*.cs
            fs = [f for f in self._dirs_with_suffix("/".join(parts[k:]), (".cs",)) if f != src]
            if fs:
                return fs[:12]
        hit = self.suffix[".cs"].get("/".join(parts))
        return [hit] if hit and hit != src else []

    def php(self, src: str, target: str) -> list[str]:
        d = posixpath.dirname(src)
        if "\\" not in target and (target.startswith("__DIR__") or target.endswith(".php") or "/" in target):
            rel = target[len("__DIR__"):] if target.startswith("__DIR__") else target
            cands = []
            if target.startswith("__DIR__") or rel.startswith("."):
                cands.append(posixpath.normpath(posixpath.join(d, rel.lstrip("/"))))
            else:
                cands += [posixpath.normpath(posixpath.join(d, rel)), posixpath.normpath(rel.lstrip("/"))]
            for c in cands:
                if c in self.paths and c != src:
                    return [c]
            tail = posixpath.normpath(rel.lstrip("/")).lstrip("./")
            hit = self.suffix[".php"].get(posixpath.splitext(tail)[0])
            return [hit] if hit and hit != src else []
        parts = [x for x in target.replace("\\", "/").split("/") if x]
        for k in range(len(parts)):
            hit = self.suffix[".php"].get("/".join(parts[k:]))
            if hit and hit != src:
                return [hit]
        if len(parts) > 1:  # `use App\Util\helper` (function) -> the namespace file of the same name
            return []
        return []

    def kotlin(self, src: str, target: str) -> list[str]:
        t = target.strip()
        if t.endswith(".*"):
            dsuf = t[:-2].replace(".", "/")
            return [f for f in self._dirs_with_suffix(dsuf, (".kt", ".kts", ".java")) if f != src][:12]
        parts = t.split(".")
        for n in (len(parts), len(parts) - 1):
            if n < 1:
                continue
            hit = self.suffix[".kt"].get("/".join(parts[:n]))
            if hit and hit != src:
                return [hit]
        # top-level declaration in a differently named file: unique type name inside the package directory
        for n in (len(parts), len(parts) - 1):
            if n < 2:
                continue
            name, dsuf = parts[n - 1], "/".join(parts[:n - 1])
            cands = [f for f in self.types.get(("kotlin", name), []) if posixpath.dirname(f).endswith(dsuf)
                     and f != src]
            if len(cands) == 1:
                return cands
        return []

    def swift(self, src: str, target: str) -> list[str]:
        mod = target.split(".")[0]
        sd = posixpath.dirname(src)
        for d in sorted(self.dir_by_base.get(mod, []), key=lambda x: (len(x), x)):
            if d == sd:
                continue
            fs = [f for f in self.dir_files.get(d, []) if f.lower().endswith(".swift") and f != src]
            if fs:
                return fs[:8]
        return []

    def ruby(self, src: str, target: str) -> list[str]:
        t = target
        d = posixpath.dirname(src)
        if t.startswith("."):
            base = posixpath.normpath(posixpath.join(d, t))
            cands = [base, base + ".rb"]
        else:
            tt = t[:-3] if t.endswith(".rb") else t
            cands = [f"lib/{tt}.rb", f"{tt}.rb", posixpath.join(d, tt + ".rb")]
            hit = self.suffix[".rb"].get(tt)
            if hit:
                cands.append(hit)
        for c in cands:
            if c in self.paths and c != src:
                return [c]
        return []

    def cinc(self, src: str, target: str) -> list[str]:
        angle = target.startswith("<")
        t = target[1:-1] if angle else target
        d = posixpath.dirname(src)
        if not angle:
            cands = [posixpath.normpath(posixpath.join(d, t)), posixpath.normpath(t)]
            cands += [posixpath.normpath(posixpath.join(pre, t)) for pre in ("include", "src")]
            for c in cands:
                if c in self.paths and c != src:
                    return [c]
        key = posixpath.normpath(t).lstrip("./") if not t.startswith("..") else posixpath.basename(t)
        hits = [h for h in self.full_suffix.get(key, []) if h != src]
        if not hits and not angle:
            hits = [h for h in self.full_suffix.get(posixpath.basename(t), []) if h != src]
        if not hits:
            return []

        def common(h: str) -> int:
            a, b = h.split("/"), src.split("/")
            n = 0
            for x, y in zip(a, b):
                if x != y:
                    break
                n += 1
            return n
        return [max(sorted(hits), key=common)]

    # ---- python
    def python(self, src: str, target: str, names: tuple) -> list[tuple[str, Optional[str]]]:
        rel = target.startswith(".")
        d = posixpath.dirname(src)
        if rel:
            level = len(target) - len(target.lstrip("."))
            base = d
            for _ in range(level - 1):
                base = posixpath.dirname(base)
            bases = [base]
            parts = [p for p in target[level:].split(".") if p]
        else:
            bases, cur = [], d
            while True:
                bases.append(cur)
                if not cur:
                    break
                cur = posixpath.dirname(cur)
            bases += [b for b in ("src", "lib") if b not in bases]
            parts = target.split(".")

        def find(ps: list[str]) -> Optional[str]:
            for b in bases:
                p = posixpath.join(b, *ps) if ps else b
                cands = ([p + ".py", p + "/__init__.py"] if ps else [posixpath.join(b, "__init__.py")])
                for c in cands:
                    if c in self.paths and c != src:
                        return c
            return None

        main = find(parts)
        if main is None and not rel and not names:
            for k in range(len(parts) - 1, 0, -1):
                main = find(parts[:k])
                if main:
                    break
        out: list[tuple[str, Optional[str]]] = [(target, main)]
        subs = []
        for n in names:
            sub = find(parts + [n])
            if sub and sub != main:
                subs.append((target + n if target.endswith(".") else target + "." + n, sub))
        if main is None and subs:
            out = []
        return out + subs

    # ---- js/ts
    def js(self, src: str, target: str) -> Optional[str]:
        if target.startswith("."):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(src), target))
        elif target.startswith(("@/", "~/")):
            base = "src/" + target[2:]
        else:
            return None
        if base.startswith(".."):
            return None
        ext = posixpath.splitext(base)[1]
        cands: list[str] = []
        if ext in _JS_EXTS:
            cands.append(base)
            stem = base[:-len(ext)]
            cands += [stem + e for e in _JS_SWAP.get(ext, ())]
        for e in _JS_EXTS:
            cands.append(base + e)
        for e in _JS_EXTS:
            cands.append(base + "/index" + e)
        for c in cands:
            if c in self.paths and c != src:
                return c
        return None

    # ---- go
    def go(self, src: str, target: str) -> Optional[str]:
        for d, mod in self.go_mods:
            if target == mod or target.startswith(mod + "/"):
                rest = target[len(mod):].lstrip("/")
                pkg = posixpath.normpath(posixpath.join(d, rest)) if (d or rest) else ""
                pkg = "" if pkg == "." else pkg
                files = [f for f in self.go_dirs.get(pkg, []) if f != src]
                if not files:
                    files = self.go_dirs.get(pkg, [])
                if not files:
                    return None
                last = target.rsplit("/", 1)[-1]
                for f in files:
                    if posixpath.basename(f) == last + ".go":
                        return f
                return files[0]
        return None

    # ---- rust
    def _rust_root(self, src: str) -> Optional[str]:
        d = posixpath.dirname(src)
        while True:
            for r in ("lib.rs", "main.rs"):
                if posixpath.join(d, r) in self.paths:
                    return d
            if not d:
                return None
            d = posixpath.dirname(d)

    @staticmethod
    def _rust_module_dir(src: str) -> str:
        d, b = posixpath.dirname(src), posixpath.basename(src)
        if b in ("lib.rs", "main.rs", "mod.rs"):
            return d
        return posixpath.join(d, b[:-3])

    def rust(self, src: str, target: str) -> Optional[str]:
        def try_mod(base: str, segs: list[str]) -> Optional[str]:
            for k in range(len(segs), 0, -1):
                p = posixpath.join(base, *segs[:k])
                for c in (p + ".rs", p + "/mod.rs"):
                    if c in self.paths and c != src:
                        return c
            return None

        if target.startswith("mod "):
            name = target[4:]
            return try_mod(self._rust_module_dir(src), [name])
        segs = target.split("::")
        root = self._rust_root(src)
        first = segs[0]
        if first == "crate" and root is not None:
            hit = try_mod(root, segs[1:])
            if hit:
                return hit
            for r in ("lib.rs", "main.rs"):
                c = posixpath.join(root, r)
                if c in self.paths and c != src:
                    return c
            return None
        if first == "self":
            return try_mod(self._rust_module_dir(src), segs[1:])
        if first == "super":
            cur = self._rust_module_dir(src)
            while segs and segs[0] == "super":
                cur = posixpath.dirname(cur)
                segs = segs[1:]
            return try_mod(cur, segs)
        if root is not None:
            return try_mod(root, segs)
        return None

    # ---- java
    def java(self, target: str) -> Optional[str]:
        t = target.replace("static ", "")
        if t.endswith(".*"):
            return None
        parts = t.split(".")
        for k in (len(parts), len(parts) - 1):
            if k >= 1:
                hit = self.java_suffix.get("/".join(parts[:k]))
                if hit:
                    return hit
        return None


def _resolve_file(res: _Resolver, fi: FileIndex, raws: list[_RawImport]) -> None:
    lang, src = fi.file.language, fi.file.path
    edges: list[ImportEdge] = []
    seen: set = set()

    def put(target: str, resolved: Optional[str]) -> None:
        k = (target, resolved)
        if k not in seen:
            seen.add(k)
            edges.append(ImportEdge(src, target, resolved))

    for ri in raws:
        if lang == "python":
            for t, r in res.python(src, ri.target, ri.names):
                put(t, r)
        elif lang in _JS_LANGS:
            put(ri.target, res.js(src, ri.target))
        elif lang == "go":
            put(ri.target, res.go(src, ri.target))
        elif lang == "rust":
            put(ri.target, res.rust(src, ri.target))
        elif lang == "java":
            put(ri.target, res.java(ri.target))
        elif lang in ("csharp", "kotlin", "swift", "ruby", "php") or lang in _C_LANGS:
            fn = {"csharp": res.csharp, "kotlin": res.kotlin, "swift": res.swift, "ruby": res.ruby,
                  "php": res.php}.get(lang, res.cinc)
            hits = fn(src, ri.target)
            if hits:
                for h in hits:
                    put(ri.target, h)
            else:
                put(ri.target, None)
        else:
            put(ri.target, None)
    fi.imports = edges


RawImport = _RawImport


def parse_file_raw(sf: SourceFile, backend: Optional[str] = None) -> tuple[FileIndex, list[RawImport]]:
    """Like :func:`parse_file` but also returns the raw (unresolved) imports,
    which can later be fed to :func:`resolve_imports`."""
    return _parse_raw(sf, backend)


def resolve_imports(root: str, file_indexes: Mapping[str, FileIndex],
                    raw_imports: Mapping[str, list[RawImport]]) -> None:
    """Resolve import edges in place for every FileIndex in ``file_indexes``
    (keyed by path), against the set of paths it contains. ``raw_imports`` maps
    path -> raw imports as returned by :func:`parse_file_raw`."""
    res = _Resolver(root, list(file_indexes), file_indexes)
    for p, fi in file_indexes.items():
        try:
            _resolve_file(res, fi, raw_imports.get(p, []))
        except Exception:
            pass


def build_index(root: str, files: list[SourceFile], backend: Optional[str] = None) -> RepoIndex:
    """Parse every file and resolve import edges against the file list."""
    idx = RepoIndex(root=root)
    raws: dict[str, list[_RawImport]] = {}
    for sf in files:
        fi, ri = _parse_raw(sf, backend)
        idx.add(fi)
        raws[sf.path] = ri
    resolve_imports(root, idx.files, raws)
    resolve_references(idx)
    return idx


# ============================================================================ OZ-011 qualified references
#
# Two stages.  (1) At parse time (`_qualify_file`, after `_finalize`): annotate
# References with ``qualifier`` / ``qtype`` and collect per-file facts (class base
# lists, import aliases, instance-attribute types).  Tree-sitter nodes are used for
# member expressions and import statements when that backend ran; the regex backend
# uses comment/string-masked text.  Local type hints (parameter annotations,
# ``x = Foo()``, ``var x Foo``) are line based and shared by both backends.
# (2) Cross-file (`resolve_references`): set ``Reference.resolved`` (symbol id or
# EXTERNAL) from self/this, import aliases, class names and the type hints, following
# the inheritance chain.  Stage 2 is derived data and is recomputed after every load.

_QL_LANGS = ("python", "javascript", "typescript", "tsx", "go", "java")
_SELF_NAMES = frozenset({"self", "this", "cls", "super"})
_CLASS_KINDS = ("class", "struct", "interface", "enum")
_FUNC_KINDS = ("function", "method")
_ID = r"[A-Za-z_$][\w$]*"
_QCHAIN_RX = re.compile(r"(?<![\w$.\]\)\}])((?:super\(\)|" + _ID + r")(?:\??\.\s*" + _ID + r")+)")
_QSKIP_LINE = re.compile(r"^\s*(?:import|from|package|using)\b")
_TYPE_TEXT_RX = re.compile(r"^[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*$")
_EXT_HEADS = {
    "python": frozenset({"str", "dict", "list", "set", "tuple", "int", "float", "bytes", "bool", "object", "type",
                         "super_", "sys", "os"}) - {"os", "sys"},
    "javascript": frozenset({"console", "Math", "JSON", "Object", "Array", "Promise", "window", "document",
                             "process", "Number", "String", "Date", "Reflect", "Symbol", "Buffer", "globalThis",
                             "Map", "Set", "RegExp", "Error", "Intl", "navigator", "localStorage"}),
    "java": frozenset({"System", "Math", "String", "Objects", "Arrays", "Collections", "Integer", "Long", "Double",
                       "Boolean", "Character", "List", "Map", "Set", "Optional", "Files", "Paths", "Thread",
                       "Collectors", "Stream", "Executors", "LocalDate", "LocalDateTime", "Instant", "Duration"}),
    "go": frozenset(),
}
_EXT_HEADS["typescript"] = _EXT_HEADS["tsx"] = _EXT_HEADS["javascript"]


# receiver types / method names that essentially always mean a language built-in, not repo code
BUILTIN_TYPES = frozenset({
    "str", "int", "float", "bool", "bytes", "bytearray", "dict", "list", "set", "tuple", "frozenset", "complex",
    "string", "number", "boolean", "any", "object", "Array", "Date", "RegExp", "Map", "Set", "Promise", "Error",
    "String", "Integer", "Long", "Double", "Boolean", "Object", "List", "ArrayList", "HashMap", "HashSet", "StringBuilder",
    "int8", "int16", "int32", "int64", "uint", "uint8", "uint16", "uint32", "uint64", "float32", "float64",
    "error", "rune", "byte",
})
BUILTIN_METHOD_NAMES = frozenset({
    "append", "extend", "update", "items", "keys", "values", "get", "pop", "remove", "setdefault", "add", "discard",
    "clear", "copy", "sort", "reverse", "insert", "index", "count", "join", "split", "rsplit", "strip", "lstrip",
    "rstrip", "replace", "startswith", "endswith", "lower", "upper", "format", "encode", "decode", "find", "rfind",
    "push", "map", "filter", "forEach", "reduce", "slice", "splice", "includes", "indexOf", "toString", "put",
    "size", "contains", "containsKey", "isEmpty", "stream", "collect", "toLowerCase", "toUpperCase", "trim",
    "equals", "hashCode", "length", "charAt", "substring", "popleft", "appendleft", "difference", "union",
    "intersection", "issubset", "splitlines", "partition", "zfill", "isdigit", "isalpha", "getOrDefault",
})


def _clean_type(t: Optional[str]) -> Optional[str]:
    """Reduce a type annotation to a plain (possibly dotted) type name, or None."""
    if not t:
        return None
    t = t.strip().strip("\"'").strip()
    t = re.sub(r"^(?:final|const|readonly|mut|volatile|static)\s+", "", t)
    t = t.lstrip("*&").replace("...", "").strip()
    if "|" in t:
        parts = [x.strip().strip("\"'") for x in t.split("|")]
        parts = [x for x in parts if x not in ("None", "null", "undefined", "")]
        if len(parts) != 1:
            return None
        t = parts[0]
    m = re.match(r"^(?:typing\.|typing_extensions\.)?(?:Optional|Final|ClassVar|Annotated|Type|type|Awaitable|"
                 r"Promise|Readonly|Partial|Required|NotRequired)\s*[\[<]\s*([^\],<>]+)", t)
    if m:
        t = m.group(1).strip().strip("\"'")
    if t.endswith("[]") or t.startswith("[]") or t.startswith("map[") or t.startswith("chan "):
        return None
    t = re.sub(r"[\[<].*$", "", t).rstrip("?!").strip()
    t = t.lstrip("*&").strip()
    return t if _TYPE_TEXT_RX.match(t) else None


def _split_commas(s: str) -> list[str]:
    out, depth, cur = [], 0, []
    for ch in s:
        if ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth = max(0, depth - 1)
        if ch == "," and depth == 0:
            out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if "".join(cur).strip():
        out.append("".join(cur))
    return out


def _paren_groups(sig: str, first_only: bool) -> list[str]:
    groups, depth, start = [], 0, None
    for i, ch in enumerate(sig):
        if ch == "(":
            if depth == 0:
                start = i + 1
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
            if depth == 0 and start is not None:
                groups.append(sig[start:i])
                start = None
                if first_only:
                    break
        elif ch in "{" and depth == 0 and groups:
            break
    return groups


def _sig_params(lang: str, sym: Symbol) -> list[tuple[str, str, bool]]:
    """(name, cleaned type, is_property_param) for annotated parameters of ``sym``."""
    sig = sym.signature or ""
    out: list[tuple[str, str, bool]] = []
    if lang == "go":
        for g in _paren_groups(sig, False):
            items = [x.strip() for x in _split_commas(g) if x.strip()]
            carry: Optional[str] = None
            typed: list[tuple[str, str]] = []
            for it in reversed(items):
                toks = it.split(None, 1)
                if len(toks) == 2:
                    carry = toks[1]
                    typed.append((toks[0], carry))
                elif carry is not None:
                    typed.append((toks[0], carry))
            for nm, ty in typed:
                ct = _clean_type(ty)
                if ct and re.fullmatch(r"\w+", nm):
                    out.append((nm, ct, False))
        return out
    if lang == "python":
        m = re.search(r"\bdef\s+\w+\s*(?:\[[^\]]*\])?\s*\(", sig)
        if not m:
            return out
        sig = sig[m.end() - 1:]
    else:
        i = sig.find(sym.name)
        if i >= 0:
            sig = sig[i + len(sym.name):]
    groups = _paren_groups(sig, True)
    if not groups:
        return out
    for it in _split_commas(groups[0]):
        it = it.strip()
        if not it:
            continue
        if lang == "python":
            m = re.match(r"^\*{0,2}(\w+)\s*:\s*(.+?)(?:\s*=.*)?$", it, re.S)
            if m:
                ct = _clean_type(m.group(2))
                if ct:
                    out.append((m.group(1), ct, False))
        elif lang == "java":
            it = re.sub(r"@\w+(?:\([^)]*\))?\s*", "", it)
            it = re.sub(r"\bfinal\s+", "", it).strip()
            toks = it.rsplit(None, 1)
            if len(toks) == 2 and re.fullmatch(r"\w+", toks[1]):
                ct = _clean_type(toks[0])
                if ct:
                    out.append((toks[1], ct, False))
        else:  # js / ts
            m = re.match(r"^((?:(?:public|private|protected|readonly)\s+)*)\.{0,3}([\w$]+)\??\s*:\s*(.+?)(?:\s*=.*)?$",
                         it, re.S)
            if m:
                ct = _clean_type(m.group(3))
                if ct:
                    out.append((m.group(2), ct, bool(m.group(1).strip())))
    return out


def _go_pkg_name(path: str) -> str:
    segs = path.split("/")
    last = segs[-1]
    if re.fullmatch(r"v\d+", last) and len(segs) > 1:
        last = segs[-2]
    return last.split(".")[0].replace("-", "_")


def _py_import_aliases(stmt: str) -> list[tuple[str, str, str]]:
    s = " ".join(stmt.replace("(", " ").replace(")", " ").replace("\\\n", " ").split())
    out: list[tuple[str, str, str]] = []
    m = re.match(r"import\s+(.+)$", s)
    if m:
        for part in m.group(1).split(","):
            mm = re.match(r"\s*([\w.]+)(?:\s+as\s+(\w+))?\s*$", part)
            if not mm:
                continue
            mod, al = mm.group(1), mm.group(2)
            if al:
                out.append((al, mod, ""))
            else:
                out.append((mod, mod, ""))
                if "." in mod:
                    top = mod.split(".")[0]
                    out.append((top, top, ""))
        return out
    m = re.match(r"from\s+(\.*[\w.]*)\s+import\s+(.+)$", s)
    if m:
        mod = m.group(1)
        for part in m.group(2).split(","):
            mm = re.match(r"\s*(\w+)(?:\s+as\s+(\w+))?\s*$", part)
            if mm:
                out.append((mm.group(2) or mm.group(1), mod, mm.group(1)))
    return out


def _js_import_aliases(stmt: str) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    m = re.match(r"import\s+(?:type\s+)?(.*?)\s*from\s*['\"]([^'\"]+)['\"]", stmt, re.S)
    if m:
        clause, mod = m.group(1), m.group(2)
        ns = re.search(r"\*\s*as\s+([\w$]+)", clause)
        if ns:
            out.append((ns.group(1), mod, ""))
        br = re.search(r"\{([^}]*)\}", clause)
        if br:
            for item in br.group(1).split(","):
                item = re.sub(r"^\s*type\s+", "", item.strip())
                mm = re.match(r"([\w$]+)(?:\s+as\s+([\w$]+))?$", item)
                if mm:
                    out.append((mm.group(2) or mm.group(1), mod, mm.group(1)))
        head = re.split(r"[{,]", clause, maxsplit=1)[0].strip()
        if head and re.fullmatch(r"[\w$]+", head):
            out.append((head, mod, "default"))
        return out
    m = re.match(r"import\s+([\w$]+)\s*=\s*require\(\s*['\"]([^'\"]+)['\"]", stmt)
    if m:
        out.append((m.group(1), m.group(2), ""))
    return out


_JS_REQ_RX = re.compile(r"(?:const|let|var)\s+(?:([\w$]+)|\{([^}]*)\})\s*=\s*require\(\s*['\"]([^'\"]+)['\"]\s*\)")


def _js_require_aliases(text: str) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []
    for m in _JS_REQ_RX.finditer(text):
        if m.group(1):
            out.append((m.group(1), m.group(3), ""))
        else:
            for item in m.group(2).split(","):
                mm = re.match(r"\s*([\w$]+)\s*(?::\s*([\w$]+))?\s*$", item)
                if mm:
                    out.append((mm.group(2) or mm.group(1), m.group(3), mm.group(1)))
    return out


def _go_import_aliases(stmt: str) -> list[tuple[str, str, str]]:
    body = re.sub(r"^\s*import\b", "", stmt)
    out: list[tuple[str, str, str]] = []
    for m in re.finditer(r'(?:^|\s|\()(?:([A-Za-z_]\w*|\.)\s+)?"([^"\n]+)"', body):
        al, path = m.group(1), m.group(2)
        if al in ("_", "."):
            continue
        out.append((al or _go_pkg_name(path), path, ""))
    return out


def _java_import_aliases(stmt: str) -> list[tuple[str, str, str]]:
    m = re.search(r"import\s+(static\s+)?([\w.]+?)(\.\*)?\s*;", stmt)
    if not m or m.group(3):
        return []
    full = m.group(2)
    last = full.split(".")[-1]
    if m.group(1):
        mod = full.rsplit(".", 1)[0] if "." in full else full
        return [(last, mod, last)]
    return [(last, full, last)]


def _import_aliases(lang: str, stmt: str) -> list[tuple[str, str, str]]:
    if lang == "python":
        return _py_import_aliases(stmt)
    if lang in _JS_LANGS:
        return _js_import_aliases(stmt)
    if lang == "go":
        return _go_import_aliases(stmt)
    if lang == "java":
        return _java_import_aliases(stmt)
    return []


_TS_IMPORT_TYPES = {
    "python": ("import_statement", "import_from_statement"),
    "javascript": ("import_statement",), "typescript": ("import_statement",), "tsx": ("import_statement",),
    "go": ("import_declaration",), "java": ("import_declaration",),
}
_TS_MEMBER_NODES = {
    # type -> (object field, name field)
    "python": {"attribute": ("object", "attribute")},
    "javascript": {"member_expression": ("object", "property")},
    "go": {"selector_expression": ("operand", "field")},
    "java": {"method_invocation": ("object", "name"), "field_access": ("object", "field")},
}
_TS_MEMBER_NODES["typescript"] = _TS_MEMBER_NODES["tsx"] = _TS_MEMBER_NODES["javascript"]
_TS_LEAF_NAMES = frozenset({"identifier", "type_identifier", "this", "self", "super", "property_identifier",
                            "field_identifier", "package_identifier", "private_property_identifier"})


def _ts_chain(n, members: dict, data: bytes, depth: int = 0) -> Optional[str]:
    if n is None or depth > 12:
        return None
    t = n.type
    if t in _TS_LEAF_NAMES:
        return data[n.start_byte:n.end_byte].decode("utf-8", "replace")
    if t in ("scoped_identifier", "scoped_type_identifier"):
        txt = data[n.start_byte:n.end_byte].decode("utf-8", "replace")
        return txt if _TYPE_TEXT_RX.match(txt) else None
    if t == "non_null_expression" and n.named_children:
        return _ts_chain(n.named_children[0], members, data, depth + 1)
    if t == "call":      # python ``super().m()``
        f = n.child_by_field_name("function")
        if f is not None and f.type == "identifier" and data[f.start_byte:f.end_byte] == b"super":
            return "super"
        return None
    if t in members:
        of, nf = members[t]
        base = _ts_chain(n.child_by_field_name(of), members, data, depth + 1)
        nm = n.child_by_field_name(nf)
        if base is None or nm is None:
            return None
        return base + "." + data[nm.start_byte:nm.end_byte].decode("utf-8", "replace")
    return None


def _ts_collect(root, data: bytes, lang: str):
    """Tree-sitter pass: qualified member uses + import statements."""
    members = _TS_MEMBER_NODES[lang]
    imp_types = _TS_IMPORT_TYPES[lang]
    qrecs: list[tuple[int, str, str]] = []
    stmts: list[str] = []
    stack = [root]
    while stack:
        n = stack.pop()
        t = n.type
        if t in imp_types:
            stmts.append(data[n.start_byte:n.end_byte].decode("utf-8", "replace"))
            continue
        if t in members:
            of, nf = members[t]
            obj, nm = n.child_by_field_name(of), n.child_by_field_name(nf)
            if nm is not None and obj is not None:
                q = _ts_chain(obj, members, data)
                if q:
                    qrecs.append((nm.start_point[0] + 1, data[nm.start_byte:nm.end_byte].decode("utf-8", "replace"), q))
        stack.extend(n.children)
    return qrecs, stmts


def _regex_qrecs(lang: str, mlines: list[str]) -> list[tuple[int, str, str]]:
    out: list[tuple[int, str, str]] = []
    for ln, line in enumerate(mlines):
        if "." not in line or _QSKIP_LINE.match(line):
            continue
        for m in _QCHAIN_RX.finditer(line):
            segs = [s.strip() for s in re.split(r"\??\.", m.group(1))]
            if segs and segs[0] == "super()":
                segs[0] = "super"
            for i in range(1, len(segs)):
                out.append((ln + 1, segs[i], ".".join(segs[:i])))
    return out


def _regex_import_stmts(lang: str, mc: str) -> list[str]:
    stmts: list[str] = []
    if lang == "python":
        lines = mc.split("\n")
        i = 0
        while i < len(lines):
            if re.match(r"^[ \t]*(?:import|from)\s+[\w.]", lines[i]):
                buf, depth = lines[i], lines[i].count("(") - lines[i].count(")")
                while (depth > 0 or buf.rstrip().endswith("\\")) and i + 1 < len(lines):
                    i += 1
                    buf += "\n" + lines[i]
                    depth += lines[i].count("(") - lines[i].count(")")
                stmts.append(buf)
            i += 1
    elif lang in _JS_LANGS:
        for m in re.finditer(r"^[ \t]*import\s+(?:type\s+)?(?:[\w$*{},\s]+?\s+from\s*)?['\"][^'\"\n]+['\"]", mc, re.M):
            stmts.append(m.group(0))
        for m in re.finditer(r"^[ \t]*import\s+[\w$]+\s*=\s*require\([^)\n]*\)", mc, re.M):
            stmts.append(m.group(0))
    elif lang == "go":
        for m in re.finditer(r"^[ \t]*import\s*\(.*?\)|^[ \t]*import\s+(?:[\w.]+\s+)?\"[^\"\n]+\"", mc, re.M | re.S):
            stmts.append(m.group(0))
    elif lang == "java":
        for m in re.finditer(r"^[ \t]*import\s+(?:static\s+)?[\w.*]+\s*;", mc, re.M):
            stmts.append(m.group(0))
    return stmts


def _parse_bases(lang: str, sym: Symbol, lines: list[str]) -> list[str]:
    sig = sym.signature or ""
    out: list[str] = []
    if lang == "python":
        m = re.search(r"\bclass\s+\w+\s*(?:\[[^\]]*\])?\s*\(", sig)
        if m:
            grp = _paren_groups(sig[m.end() - 1:], True)
            for it in _split_commas(grp[0] if grp else ""):
                it = it.strip()
                if not it or "=" in it.split("[")[0] or it.startswith("*"):
                    continue
                ct = _clean_type(it)
                if ct and ct not in ("object", "Generic", "Protocol", "ABC", "metaclass"):
                    out.append(ct)
    elif lang in _JS_LANGS or lang == "java":
        txt = re.sub(r"\s+", " ", sig)
        for kw in ("extends", "implements"):
            m = re.search(r"\b" + kw + r"\s+(.+?)(?=\s+(?:extends|implements|permits)\b|\s*\{|$)", txt)
            if m:
                for it in _split_commas(m.group(1)):
                    ct = _clean_type(it.strip())
                    if ct:
                        out.append(ct)
    elif lang == "go" and sym.kind in ("struct", "interface", "class"):
        for ln in range(sym.start_line + 1, min(sym.end_line, len(lines) + 1)):
            m = re.match(r"^\s*\*?([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)?)\s*(?:`[^`]*`)?\s*$", lines[ln - 1])
            if m:
                out.append(m.group(1))
    return out


_PY_HINT_ANN = re.compile(r"^\s*([A-Za-z_]\w*)\s*:\s*([^=\n]+?)\s*(?:=.*)?$")
_PY_HINT_NEW = re.compile(r"^\s*([A-Za-z_]\w*)\s*=\s*(?:await\s+)?([A-Za-z_][\w.]*)\s*\(")
_PY_HINT_WITH = re.compile(r"\bwith\s+([A-Za-z_][\w.]*)\s*\([^)]*\)\s+as\s+(\w+)")
_PY_SELF_ATTR = re.compile(r"\bself\.(\w+)\s*(?::\s*([A-Za-z_][\w.\[\], |\"']*?))?\s*=\s*(?:await\s+)?([A-Za-z_][\w.]*)\s*(\()?")
_PY_SELF_ANN = re.compile(r"\bself\.(\w+)\s*:\s*([A-Za-z_][\w.\[\]|\"' ]*?)\s*(?:=|$)")
_TS_HINT_NEW = re.compile(r"^\s*(?:export\s+)?(?:(?:const|let|var)\s+)?([\w$]+)\s*(?::\s*([^=;]+?))?\s*=\s*(?:await\s+)?new\s+([A-Za-z_$][\w$.]*)")
_TS_HINT_DECL = re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([\w$]+)\s*:\s*([^=;]+)")
_TS_THIS_NEW = re.compile(r"\bthis\.([\w$]+)\s*=\s*(?:await\s+)?new\s+([A-Za-z_$][\w$.]*)")
_TS_THIS_ASSIGN = re.compile(r"\bthis\.([\w$]+)\s*=\s*([\w$]+)\s*;?\s*$")
_TS_FIELD = re.compile(r"^\s*(?:(?:public|private|protected|readonly|static|declare|override)\s+)*([\w$]+)[?!]?\s*:\s*([^=;(]+?)\s*(?:=.*)?;?\s*$")
_GO_VAR_T = re.compile(r"^\s*var\s+(\w+)\s+(\*?[\w.]+)")
_GO_VAR_LIT = re.compile(r"^\s*var\s+(\w+)\s*=\s*&?([\w.]+)\s*\{")
_GO_SHORT_LIT = re.compile(r"^\s*(\w+)\s*(?:,\s*\w+)*\s*:=\s*&?([\w.]+)\s*\{")
_GO_SHORT_NEW = re.compile(r"^\s*(\w+)\s*(?:,\s*\w+)*\s*:=\s*(?:(\w+)\.)?New([A-Z]\w*)\s*\(")
_GO_FIELD = re.compile(r"^\s*([A-Za-z_]\w*)\s+(\*?[\w.\[\]]+)\s*(?:`[^`]*`)?\s*$")
_JV_DECL = re.compile(r"^\s*(?:(?:final|static|private|public|protected|volatile|transient)\s+)*(?:var|([A-Z][\w.]*)(?:<[^;=()]*>)?)\s+(\w+)\s*(?:=\s*(?:new\s+([A-Z][\w.]*))?|;|:)")
_JV_THIS_ASSIGN = re.compile(r"\bthis\.(\w+)\s*=\s*(\w+)\s*;")
_PY_NOT_VAR = frozenset({"else", "try", "finally", "lambda", "class", "def", "return", "yield", "pass", "print"})


class _QualFile:
    """Per-file qualification (stage 1)."""

    def __init__(self, sf: SourceFile, fi: FileIndex, text: str):
        self.sf, self.fi, self.lang = sf, fi, sf.language or ""
        self.text = text
        self.mc = _mask(text, self.lang, False)
        self.m = _mask(text, self.lang, True)
        self.mlines = self.m.split("\n")
        self.clines = self.mc.split("\n")
        n = max([s.end_line for s in fi.symbols] + [len(self.mlines)]) + 2
        self.owner: list[Optional[str]] = [None] * n
        for s in sorted(fi.symbols, key=lambda s: -(s.end_line - s.start_line)):
            for ln in range(s.start_line, s.end_line + 1):
                self.owner[ln] = s.id
        self.sym = {s.id: s for s in fi.symbols}
        self._hints: dict[Optional[str], dict[str, str]] = {}

    # ---- local type hints
    def _line_hints(self, ln: int, out: dict[str, str]) -> None:
        line = self.clines[ln - 1] if 0 < ln <= len(self.clines) else ""
        if not line.strip():
            return
        lang = self.lang
        if lang == "python":
            m = _PY_HINT_NEW.match(line)
            if m:
                out[m.group(1)] = m.group(2)
            m = _PY_HINT_ANN.match(line)
            if m and m.group(1) not in _PY_NOT_VAR:
                ct = _clean_type(m.group(2))
                if ct:
                    out[m.group(1)] = ct
            for m in _PY_HINT_WITH.finditer(line):
                out[m.group(2)] = m.group(1)
        elif lang in _JS_LANGS:
            m = _TS_HINT_NEW.match(line)
            if m:
                out[m.group(1)] = _clean_type(m.group(2)) or m.group(3)
            else:
                m = _TS_HINT_DECL.match(line)
                if m:
                    ct = _clean_type(m.group(2))
                    if ct:
                        out[m.group(1)] = ct
        elif lang == "go":
            m = _GO_VAR_T.match(line)
            if m:
                ct = _clean_type(m.group(2))
                if ct:
                    out[m.group(1)] = ct
            m = _GO_VAR_LIT.match(line) or _GO_SHORT_LIT.match(line)
            if m:
                out[m.group(1)] = m.group(2)
            m = _GO_SHORT_NEW.match(line)
            if m:
                out[m.group(1)] = (m.group(2) + "." if m.group(2) else "") + m.group(3)
        elif lang == "java":
            m = _JV_DECL.match(line)
            if m:
                t = m.group(1) or m.group(3)
                if t and m.group(2) not in ("return",):
                    out[m.group(2)] = t

    def _own_hints(self, sid: Optional[str]) -> dict[str, str]:
        out: dict[str, str] = {}
        sym = self.sym.get(sid) if sid else None
        if sym is not None and sym.kind in _FUNC_KINDS:
            for nm, ty, _ in _sig_params(self.lang, sym):
                out[nm] = ty
            lo, hi = sym.start_line + 1, sym.end_line
        elif sym is not None:
            return out
        else:
            lo, hi = 1, len(self.clines)
        for ln in range(lo, min(hi, len(self.clines)) + 1):
            if self.owner[ln] == sid:
                self._line_hints(ln, out)
        return out

    def hints(self, sid: Optional[str]) -> dict[str, str]:
        got = self._hints.get(sid)
        if got is not None:
            return got
        chain = [sid]
        cur = self.sym.get(sid) if sid else None
        while cur is not None and cur.parent and cur.parent in self.sym:
            par = self.sym[cur.parent]
            if par.kind not in _CLASS_KINDS:     # class scope is not enclosing for its methods
                chain.append(par.id)
            cur = par
        chain.append(None)
        merged: dict[str, str] = {}
        for c in reversed(chain):
            merged.update(self._own_hints_cached(c))
        self._hints[sid] = merged
        return merged

    def _own_hints_cached(self, sid):
        key = ("own", sid)
        got = self._hints.get(key)  # type: ignore[arg-type]
        if got is None:
            got = self._hints[key] = self._own_hints(sid)  # type: ignore[index]
        return got

    # ---- instance attribute types
    def attr_types(self) -> dict[str, dict[str, str]]:
        res: dict[str, dict[str, str]] = {}
        classes = [s for s in self.fi.symbols if s.kind in _CLASS_KINDS]
        lang = self.lang
        for c in classes:
            attrs: dict[str, str] = {}
            for ln in range(c.start_line + 1, min(c.end_line, len(self.clines)) + 1):
                line = self.clines[ln - 1]
                if not line.strip():
                    continue
                own = self.owner[ln]
                osym = self.sym.get(own) if own else None
                direct = own == c.id
                # innermost enclosing class of the line must be ``c``
                if not direct:
                    cur, ok = osym, False
                    while cur is not None:
                        if cur.parent == c.id:
                            ok = True
                            break
                        if cur.kind in _CLASS_KINDS:
                            break
                        cur = self.sym.get(cur.parent) if cur.parent else None
                    if not ok:
                        continue
                    mh = self.hints(own)
                else:
                    mh = {}
                if lang == "python":
                    for m in _PY_SELF_ANN.finditer(line):
                        ct = _clean_type(m.group(2))
                        if ct:
                            attrs[m.group(1)] = ct
                    for m in _PY_SELF_ATTR.finditer(line):
                        if m.group(1) in attrs:
                            continue
                        if m.group(4):                          # self.x = Foo(...)
                            attrs[m.group(1)] = m.group(3)
                        elif m.group(3) in mh:                  # self.x = param
                            attrs[m.group(1)] = mh[m.group(3)]
                    if direct:
                        m = _PY_HINT_ANN.match(line)
                        if m and m.group(1) not in _PY_NOT_VAR:
                            ct = _clean_type(m.group(2))
                            if ct:
                                attrs.setdefault(m.group(1), ct)
                elif lang in _JS_LANGS:
                    m = _TS_THIS_NEW.search(line)
                    if m:
                        attrs.setdefault(m.group(1), m.group(2))
                    m = _TS_THIS_ASSIGN.search(line)
                    if m and m.group(2) in mh:
                        attrs.setdefault(m.group(1), mh[m.group(2)])
                    if direct:
                        m = _TS_FIELD.match(line)
                        if m:
                            ct = _clean_type(m.group(2))
                            if ct:
                                attrs.setdefault(m.group(1), ct)
                elif lang == "java":
                    m = _JV_THIS_ASSIGN.search(line)
                    if m and m.group(2) in mh:
                        attrs.setdefault(m.group(1), mh[m.group(2)])
                    if direct:
                        m = _JV_DECL.match(line)
                        if m:
                            t = m.group(1) or m.group(3)
                            if t:
                                attrs.setdefault(m.group(2), t)
                elif lang == "go" and direct:
                    m = _GO_FIELD.match(line)
                    if m:
                        ct = _clean_type(m.group(2))
                        if ct:
                            attrs.setdefault(m.group(1), ct)
            if lang in _JS_LANGS:       # constructor parameter properties
                for s in self.fi.symbols:
                    if s.parent == c.id and s.name == "constructor":
                        for nm, ty, prop in _sig_params(lang, s):
                            if prop:
                                attrs.setdefault(nm, ty)
            if attrs:
                res[c.id] = attrs
        return res


def _qualify_file(sf: SourceFile, fi: FileIndex, text: str, ts_root=None, ts_data: Optional[bytes] = None) -> None:
    """Stage 1: fill Reference.qualifier/qtype and FileIndex.bases/aliases/attr_types."""
    lang = sf.language or ""
    if lang not in _QL_LANGS:
        return
    q = _QualFile(sf, fi, text)
    stmts: list[str]
    if ts_root is not None and ts_data is not None:
        qrecs, stmts = _ts_collect(ts_root, ts_data, lang)
    else:
        qrecs = _regex_qrecs(lang, q.mlines)
        stmts = _regex_import_stmts(lang, q.mc)
    aliases: dict[str, list[str]] = {}
    for st in stmts:
        for local, mod, member in _import_aliases(lang, st):
            aliases.setdefault(local, [mod, member])
    if lang in _JS_LANGS:
        for local, mod, member in _js_require_aliases(q.mc):
            aliases.setdefault(local, [mod, member])
    fi.aliases = aliases
    bases: dict[str, list[str]] = {}
    for s in fi.symbols:
        if s.kind in _CLASS_KINDS:
            b = _parse_bases(lang, s, q.clines)
            if b:
                bases[s.id] = b
    fi.bases = bases
    fi.attr_types = q.attr_types()
    # annotate references
    by_key: dict[tuple[int, str], list[int]] = {}
    for i, r in enumerate(fi.references):
        by_key.setdefault((r.line, r.name), []).append(i)
    seen: set = set()
    extra: list[Reference] = []
    for line, name, qual in qrecs:
        key = (line, name)
        idxs = by_key.get(key)
        if (line, name, qual) in seen:
            continue
        if not idxs:
            if len(name) < 2 or not _noise(lang, name) or line < 1 or line > len(q.mlines):
                continue
            src_line = q.mlines[line - 1]
            kind = "call" if re.search(r"(?<![\w$])" + re.escape(name) + r"\s*(?:<[^<>()]*>)?\(", src_line) else "name"
            syn = Reference(sf.path, q.owner[line] if line < len(q.owner) else None, name, line, kind, qonly=True)
            fi.references.append(syn)
            by_key[key] = idxs = [len(fi.references) - 1]
        seen.add((line, name, qual))
        first = fi.references[idxs[0]]
        tgt = None
        for i in idxs:
            if fi.references[i].qualifier is None:
                tgt = fi.references[i]
                break
        if tgt is None:
            tgt = Reference(first.src_path, first.src_symbol, first.name, first.line, first.kind, qonly=first.qonly)
            extra.append(tgt)
        tgt.qualifier = qual
        head = qual.split(".")[0]
        if head not in _SELF_NAMES:
            th = q.hints(tgt.src_symbol).get(head)
            if th:
                tgt.qtype = th
    if extra:
        fi.references.extend(extra)
        fi.references.sort(key=lambda r: r.line)


class _QResolver:
    """Stage 2: cross-file resolution over a RepoIndex."""

    def __init__(self, index: RepoIndex):
        self.index = index
        self.files = index.files
        self.sym = index.symbol_by_id()
        self.top: dict[str, dict[str, list[Symbol]]] = {}
        self.cls_by_file: dict[str, dict[str, list[Symbol]]] = {}
        self.classes: dict[str, list[Symbol]] = {}
        self.members: dict[str, dict[str, list[Symbol]]] = {}
        self.go_types: dict[tuple[str, str], Symbol] = {}
        self.repo_names: set[str] = set()
        self.cache: dict = {}
        for p in self.files:
            for part in p.split("/"):
                self.repo_names.add(part.rsplit(".", 1)[0] if "." in part else part)
        for p in sorted(self.files):
            fi = self.files[p]
            for s in fi.symbols:
                if s.parent is None:
                    self.top.setdefault(p, {}).setdefault(s.name, []).append(s)
                else:
                    self.members.setdefault(s.parent, {}).setdefault(s.name, []).append(s)
                if s.kind in _CLASS_KINDS:
                    self.cls_by_file.setdefault(p, {}).setdefault(s.name, []).append(s)
                    self.classes.setdefault(s.name, []).append(s)
                    if fi.file.language == "go":
                        self.go_types.setdefault((posixpath.dirname(p), s.name), s)
        for p in sorted(self.files):          # go methods declared in another file of the package
            fi = self.files[p]
            if fi.file.language != "go":
                continue
            for s in fi.symbols:
                if s.parent is None and s.kind in _FUNC_KINDS and "." in s.qualname:
                    owner = self.go_types.get((posixpath.dirname(p), s.qualname.split(".")[0]))
                    if owner is not None:
                        self.members.setdefault(owner.id, {}).setdefault(s.name, []).append(s)
                        self.cache[("goowner", s.id)] = owner
        self.edge_maps: dict[str, dict[str, str]] = {}

    # ---- helpers
    def edges(self, fi: FileIndex) -> dict[str, str]:
        m = self.edge_maps.get(fi.path)
        if m is None:
            m = {}
            for e in fi.imports:
                if e.resolved_path and e.resolved_path in self.files:
                    m.setdefault(e.target.replace("static ", "").strip(), e.resolved_path)
            self.edge_maps[fi.path] = m
        return m

    def is_external(self, fi: FileIndex, mod: str) -> bool:
        if mod.startswith((".", "@/", "~/")):
            return False
        segs = [s for s in re.split(r"[./]", mod.lstrip("@")) if s]
        if not segs:
            return False
        return segs[0] not in self.repo_names and segs[-1] not in self.repo_names

    def owner_class(self, sid: Optional[str]) -> Optional[Symbol]:
        cur = self.sym.get(sid) if sid else None
        guard = 0
        while cur is not None and guard < 30:
            guard += 1
            if cur.kind in _CLASS_KINDS:
                return cur
            go = self.cache.get(("goowner", cur.id))
            if go is not None:
                return go
            if cur.parent is None and cur.kind in _FUNC_KINDS and "." in cur.qualname:
                fi = self.files.get(cur.path)
                if fi is not None and fi.file.language == "go":
                    return self.go_types.get((posixpath.dirname(cur.path), cur.qualname.split(".")[0]))
            cur = self.sym.get(cur.parent) if cur.parent else None
        return None

    def top_sym(self, path: str, name: str) -> Optional[Symbol]:
        lst = self.top.get(path, {}).get(name)
        if not lst:
            return None
        for s in lst:
            if s.kind in _CLASS_KINDS:
                return s
        return lst[0]

    def go_pkg_files(self, path: str) -> list[str]:
        d = posixpath.dirname(path)
        return [p for p, f in sorted(self.files.items())
                if posixpath.dirname(p) == d and f.file.language == "go" and not p.endswith("_test.go")]

    # ---- alias resolution
    def resolve_alias(self, fi: FileIndex, key: str, depth: int = 0):
        ck = ("alias", fi.path, key)
        if ck in self.cache:
            return self.cache[ck]
        self.cache[ck] = None
        ent = fi.aliases.get(key)
        res = None
        if ent:
            mod, member = ent
            lang = fi.file.language
            ed = self.edges(fi)
            if lang == "python":
                if member:
                    p = ed.get(_dotjoin(mod, member))
                    if p:
                        res = ("module", [p])
                    else:
                        p = ed.get(mod)
                        if p:
                            sym = self.top_sym(p, member)
                            if sym is not None:
                                res = ("symbol", sym)
                            elif depth < 3 and member in self.files[p].aliases:
                                res = self.resolve_alias(self.files[p], member, depth + 1)
                else:
                    p = ed.get(mod)
                    if p:
                        res = ("module", [p])
            elif lang in _JS_LANGS:
                p = ed.get(mod)
                if p:
                    if not member:
                        res = ("module", [p])
                    else:
                        nm = key if member == "default" else member
                        sym = self.top_sym(p, nm)
                        if sym is None and member == "default":
                            tops = [s for s in self.files[p].symbols if s.parent is None and s.kind in _CLASS_KINDS + _FUNC_KINDS]
                            sym = tops[0] if len(tops) == 1 else None
                        if sym is None and depth < 3 and member in self.files[p].aliases:
                            res = self.resolve_alias(self.files[p], member, depth + 1)
                        elif sym is not None:
                            res = ("symbol", sym)
            elif lang == "go":
                p = ed.get(mod)
                if p:
                    res = ("module", self.go_pkg_files(p))
            elif lang == "java":
                p = ed.get(mod) or (ed.get(_dotjoin(mod, member)) if member else None)
                if p:
                    sym = self.top_sym(p, member) if member else None
                    if sym is None and member:
                        owner = self.top_sym(p, mod.split(".")[-1])
                        if owner is not None:
                            ms = self.members.get(owner.id, {}).get(member)
                            sym = ms[0] if ms else None
                    if sym is not None:
                        res = ("symbol", sym)
            if res is None and self.is_external(fi, mod):
                res = ("external", None)
        self.cache[ck] = res
        return res

    # ---- types / classes
    def type_to_class(self, fi: FileIndex, text: Optional[str], depth: int = 0) -> Optional[Symbol]:
        if not text or depth > 4:
            return None
        ck = ("t2c", fi.path, text)
        if ck in self.cache:
            return self.cache[ck]
        res = self._type_to_class(fi, text, depth)
        self.cache[ck] = res
        return res

    def _type_to_class(self, fi: FileIndex, text: str, depth: int) -> Optional[Symbol]:
        segs = text.split(".")
        last = segs[-1]
        if len(segs) > 1:
            for k in range(len(segs) - 1, 0, -1):
                al = self.resolve_alias(fi, ".".join(segs[:k]))
                if al and al[0] == "module":
                    rest = segs[k:]
                    for f in al[1]:
                        c = self.top_sym(f, rest[0])
                        if c is not None and c.kind in _CLASS_KINDS:
                            return c
                    break
                if al and al[0] == "symbol" and al[1].kind in _CLASS_KINDS:
                    return al[1]
        own = self.cls_by_file.get(fi.path, {}).get(last)
        if own and len(segs) == 1:
            tops = [c for c in own if c.parent is None]
            return (tops or own)[0]
        if len(segs) == 1:
            al = self.resolve_alias(fi, last)
            if al and al[0] == "symbol" and al[1].kind in _CLASS_KINDS:
                return al[1]
            if al and al[0] == "external":
                return None
        cands = self.classes.get(last)
        if not cands:
            return None
        d = posixpath.dirname(fi.path)
        same_dir = [c for c in cands if posixpath.dirname(c.path) == d]
        lang = fi.file.language
        if lang in ("go", "java") and same_dir:
            return same_dir[0]
        imported = {e.resolved_path for e in fi.imports if e.resolved_path}
        imp = [c for c in cands if c.path in imported]
        if len(imp) == 1:
            return imp[0]
        if len(cands) == 1:
            return cands[0]
        if same_dir:
            return same_dir[0]
        return None

    def base_ids(self, cls: Symbol) -> list[str]:
        fi = self.files.get(cls.path)
        if fi is None:
            return []
        got = fi.base_resolved.get(cls.id)
        if got is not None:
            return got
        out: list[str] = []
        for b in fi.bases.get(cls.id, []):
            c = self.type_to_class(fi, b)
            if c is not None and c.id != cls.id and c.id not in out:
                out.append(c.id)
        fi.base_resolved[cls.id] = out
        return out

    def lookup_method(self, cls: Optional[Symbol], name: str, skip_own: bool = False,
                      seen: Optional[set] = None) -> Optional[Symbol]:
        if cls is None:
            return None
        seen = seen if seen is not None else set()
        if cls.id in seen:
            return None
        seen.add(cls.id)
        if not skip_own:
            ms = self.members.get(cls.id, {}).get(name)
            if ms:
                for s in ms:
                    if s.kind in _FUNC_KINDS:
                        return s
                return ms[0]
        for bid in self.base_ids(cls):
            hit = self.lookup_method(self.sym.get(bid), name, False, seen)
            if hit is not None:
                return hit
        return None

    def attr_class(self, cls: Optional[Symbol], attr: str, seen: Optional[set] = None) -> Optional[Symbol]:
        if cls is None:
            return None
        seen = seen if seen is not None else set()
        if cls.id in seen:
            return None
        seen.add(cls.id)
        fi = self.files.get(cls.path)
        if fi is not None:
            t = fi.attr_types.get(cls.id, {}).get(attr)
            if t:
                c = self.type_to_class(fi, t)
                if c is not None:
                    return c
        for bid in self.base_ids(cls):
            c = self.attr_class(self.sym.get(bid), attr, seen)
            if c is not None:
                return c
        return None

    def walk_chain(self, cls: Optional[Symbol], mids: list[str], name: str, skip_own: bool = False):
        cur = cls
        for s in mids:
            cur = self.attr_class(cur, s)
            if cur is None:
                return None
        return self.lookup_method(cur, name, skip_own and not mids)

    # ---- one reference
    def resolve_one(self, fi: FileIndex, r: Reference) -> Optional[str]:
        lang = fi.file.language or ""
        q = r.qualifier
        if not q:
            if r.kind == "import":
                return None
            ent = fi.aliases.get(r.name)
            if ent is None:
                return None
            al = self.resolve_alias(fi, r.name)
            if al and al[0] == "symbol":
                return al[1].id
            if al and al[0] == "external":
                return EXTERNAL
            return None
        segs = q.split(".")
        head, name = segs[0], r.name
        if head in _SELF_NAMES:
            cls = self.owner_class(r.src_symbol)
            if cls is None:
                return None
            hit = self.walk_chain(cls, segs[1:], name, skip_own=(head == "super"))
            if hit is None and len(segs) > 1 and name in BUILTIN_METHOD_NAMES:
                return EXTERNAL                 # self.items.append(...): attribute of a built-in container
            return hit.id if hit else None
        if r.qtype:
            cls = self.type_to_class(fi, r.qtype)
            if cls is not None:
                hit = self.walk_chain(cls, segs[1:], name)
                return hit.id if hit else None
            th = r.qtype.split(".")[0]
            if r.qtype in BUILTIN_TYPES and r.qtype not in self.classes:
                return EXTERNAL
            al = self.resolve_alias(fi, th) if th in fi.aliases else None
            if al and al[0] == "external":
                return EXTERNAL
            return None
        for k in range(len(segs), 0, -1):
            key = ".".join(segs[:k])
            if key not in fi.aliases:
                continue
            al = self.resolve_alias(fi, key)
            if al is None:
                return None
            if al[0] == "external":
                return EXTERNAL
            rest = segs[k:]
            if al[0] == "symbol":
                if al[1].kind in _CLASS_KINDS:
                    hit = self.walk_chain(al[1], rest, name)
                    return hit.id if hit else None
                return None
            files = al[1]
            if lang == "python":
                mod = ".".join(x for x in fi.aliases[key][:2] if x) if fi.aliases[key][1] else fi.aliases[key][0]
                ed = self.edges(fi)
                while rest:
                    p = ed.get(mod + "." + rest[0])
                    if p is None:
                        sub = self._py_submodule(files, rest[0])
                        if sub is None:
                            break
                        p = sub
                    files, mod, rest = [p], mod + "." + rest[0], rest[1:]
            if not rest:
                for f in files:
                    s = self.top_sym(f, name)
                    if s is not None:
                        return s.id
                return None
            for f in files:
                c = self.top_sym(f, rest[0])
                if c is not None and c.kind in _CLASS_KINDS:
                    hit = self.walk_chain(c, rest[1:], name)
                    return hit.id if hit else None
            return None
        if head in _EXT_HEADS.get(lang, ()) and head not in self.cls_by_file.get(fi.path, {}) \
                and head not in self.classes:
            return EXTERNAL
        cls = self.type_to_class(fi, head) if (head[:1].isupper() or head in self.classes) else None
        if cls is not None:
            hit = self.walk_chain(cls, segs[1:], name)
            return hit.id if hit else None
        return None

    def _py_submodule(self, files: list[str], seg: str) -> Optional[str]:
        for f in files:
            if f.endswith("/__init__.py") or f == "__init__.py":
                d = posixpath.dirname(f)
                for cand in (posixpath.join(d, seg + ".py"), posixpath.join(d, seg, "__init__.py")):
                    if cand in self.files:
                        return cand
        return None

    def run(self) -> dict:
        st = {"refs": 0, "qualified": 0, "resolved": 0, "external": 0, "qualified_resolved": 0,
              "qualified_external": 0, "unqualified_resolved": 0}
        inherit: list[tuple[str, str]] = []
        for p in sorted(self.files):
            fi = self.files[p]
            fi.base_resolved = {}
            for s in fi.symbols:
                if s.kind in _CLASS_KINDS:
                    self.base_ids(s)
        for p in sorted(self.files):
            fi = self.files[p]
            lang = fi.file.language or ""
            for r in fi.references:
                r.resolved = None
                if r.kind != "import":
                    st["refs"] += 1
                if lang not in _QL_LANGS:
                    continue
                if r.qualifier:
                    st["qualified"] += 1
                try:
                    res = self.resolve_one(fi, r)
                except Exception:
                    res = None
                if res is None:
                    continue
                r.resolved = res
                if res == EXTERNAL:
                    st["external"] += 1
                    st["qualified_external"] += 1 if r.qualifier else 0
                else:
                    st["resolved"] += 1
                    if r.qualifier:
                        st["qualified_resolved"] += 1
                    else:
                        st["unqualified_resolved"] += 1
            for s in fi.symbols:
                if s.kind not in _CLASS_KINDS:
                    continue
                bids = fi.base_resolved.get(s.id, [])
                for b in bids:
                    inherit.append((s.id, b))
                if not bids:
                    continue
                for mname, ms in self.members.get(s.id, {}).items():
                    if mname in ("__init__", "constructor", "__new__", "init") or not ms:
                        continue
                    m = ms[0]
                    if m.kind not in _FUNC_KINDS:
                        continue
                    seen: set = {s.id}
                    for bid in bids:
                        hit = self.lookup_method(self.sym.get(bid), mname, False, seen)
                        if hit is not None:
                            inherit.append((m.id, hit.id))
                            break
        # go: methods declared in other files of the package
        self.index.inherit_edges = sorted(set(inherit))
        return st


def _dotjoin(mod: str, member: str) -> str:
    return mod + member if mod.endswith(".") else mod + "." + member


def resolve_references(index: RepoIndex) -> dict:
    """Resolve qualified references (OZ-011): set ``Reference.resolved`` to the
    target symbol id (``EXTERNAL`` when the target is provably outside the repo)
    and compute class inheritance edges on ``index.inherit_edges``.

    Idempotent and derived: everything is recomputed from scratch, so it is safe
    to call after loading a cached/bundled index. ``CTXFORGE_NO_RESOLVE=1`` turns
    the stage off (references keep only their name; used for A/B measurement).
    Returns counters (also stored in ``index.resolve_stats``)."""
    for fi in index.files.values():
        for r in fi.references:
            r.resolved = None
        fi.base_resolved = {}
    index.inherit_edges = []
    index.refs_resolved = True
    if os.environ.get("CTXFORGE_NO_RESOLVE"):
        index.resolve_stats = {}
        return {}
    try:
        stats = _QResolver(index).run()
    except Exception:
        stats = {}
    index.resolve_stats = stats
    return stats
