"""Core data contract shared by every ctxforge module.

Pipeline: scanner -> parser -> (graph/rank) -> packer -> render.

    scanner.scan()      -> list[SourceFile]
    parser              -> FileIndex per file  (symbols, references, imports)
    RepoIndex           -> aggregate of FileIndex objects keyed by path
    rank                -> list[Candidate]     (score + reasons + per-resolution cost/text)
    packer              -> PackResult          (chosen (Candidate, Resolution) pairs)

Conventions (all modules MUST follow):
  * ``path`` is always repo-root-relative, POSIX separators ("src/a/b.py").
  * Line numbers are 1-based and inclusive on both ends.
  * Symbol ids are ``"<path>::<qualname>"``; qualname uses "." for nesting
    ("Foo.bar"). Overloaded/duplicate qualnames in a file get a "#2", "#3"...
    suffix appended to the qualname by the parser so ids stay unique.
  * Everything here is pure data; no I/O except SourceFile.read_text().
"""
from __future__ import annotations

import enum
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional

SYMBOL_KINDS = (
    "function", "class", "method", "interface", "struct",
    "enum", "const", "type", "module",
)
REFERENCE_KINDS = ("call", "import", "name")


_LINE_SPLIT = re.compile(r"\r\n|\r|\n")


def split_lines(text: str) -> list[str]:
    """Split on ``\\n``/``\\r\\n``/``\\r`` only; no trailing empty element."""
    parts = _LINE_SPLIT.split(text)
    if parts and parts[-1] == "":
        parts.pop()
    return parts


@dataclass
class SourceFile:
    """A file selected by the scanner.

    ``path``: repo-relative posix path. ``abs_path``: absolute filesystem path.
    ``language``: one of python, javascript, typescript, tsx, go, rust, java, csharp,
    php, kotlin, swift, c, cpp, ruby, markdown, json, yaml, toml, other (None only if
    unknown/unset).
    ``sha1``: hex digest of raw bytes (cache key together with mtime).
    Text is read lazily via :meth:`read_text` and memoised.
    """

    path: str
    abs_path: str
    language: Optional[str]
    size: int
    mtime: float
    sha1: str
    _text: Optional[str] = field(default=None, repr=False, compare=False)
    _lines: Optional[list] = field(default=None, repr=False, compare=False)

    def read_text(self) -> str:
        """Return decoded file text (utf-8, undecodable bytes replaced); cached."""
        if self._text is None:
            self._text = Path(self.abs_path).read_bytes().decode("utf-8-sig", errors="replace")
        return self._text

    def lines(self) -> list[str]:
        """Text split into lines (no line terminators); index i == line i+1."""
        # Only \n, \r\n and \r end a line (same convention as the parsers);
        # str.splitlines() would also split on \f, \x1c-\x1e, \x85, U+2028/9
        # and shift every later symbol's line range.
        # memoised: callers treat the list as read-only
        if self._lines is None:
            self._lines = split_lines(self.read_text())
        return self._lines


@dataclass
class Symbol:
    """A definition (function, class, ...) found in a file.

    ``signature``: the declaration header only (e.g. ``def f(a, b=1) -> int:``),
    single logical line(s), no body. ``parent``: symbol id of the enclosing
    symbol or None for top level.
    """

    id: str
    name: str
    qualname: str
    kind: str
    path: str
    start_line: int
    end_line: int
    signature: str
    docstring: Optional[str] = None
    parent: Optional[str] = None

    @staticmethod
    def make_id(path: str, qualname: str) -> str:
        return f"{path}::{qualname}"

    @property
    def line_count(self) -> int:
        return self.end_line - self.start_line + 1


@dataclass
class Reference:
    """A use of a name inside a file.

    ``src_symbol``: id of the innermost enclosing symbol, or None at module level.
    ``name``: the referenced identifier (last segment, e.g. ``bar`` for ``a.bar()``).
    ``kind``: "call" | "import" | "name".
    """

    src_path: str
    src_symbol: Optional[str]
    name: str
    line: int
    kind: str = "name"
    # OZ-011 (optional, backward compatible): ``qualifier`` is the receiver text of a
    # qualified use ("self", "this", "os.path", "client" for ``client.get()``);
    # ``qtype`` the locally inferred type name of the qualifier's first segment
    # (parameter annotation / ``x = Foo()`` / ``var x Foo``); ``resolved`` is the
    # symbol id the reference was resolved to by ``parser.resolve_references``
    # (``EXTERNAL`` when it provably targets code outside the repo).
    qualifier: Optional[str] = None
    resolved: Optional[str] = field(default=None, compare=False)
    qtype: Optional[str] = None
    # True for a qualified use of a name the plain extractor filters as noise
    # (``self.cache.get()``): kept in the index but only used when it resolves.
    qonly: bool = False


EXTERNAL = "@external"   # Reference.resolved value: target lives outside the repository


@dataclass
class ImportEdge:
    """An import statement. ``target`` is the raw module text as written
    ("os.path", "./utils", "github.com/x/y"); ``resolved_path`` is the
    repo-relative file it resolves to, or None for external/unresolved."""

    src_path: str
    target: str
    resolved_path: Optional[str] = None


@dataclass
class FileIndex:
    """Parser output for one file."""

    file: SourceFile
    symbols: list[Symbol] = field(default_factory=list)
    references: list[Reference] = field(default_factory=list)
    imports: list[ImportEdge] = field(default_factory=list)
    # OZ-011 (optional): per-file facts for reference resolution. ``bases`` maps a
    # class symbol id -> raw base type texts; ``aliases`` maps a local name ->
    # [module_text, member] (member "" for whole-module aliases); ``attr_types``
    # maps a class symbol id -> {attribute: type text}. ``base_resolved`` (class id
    # -> base symbol ids) is derived by ``resolve_references`` and never persisted.
    bases: dict = field(default_factory=dict)
    aliases: dict = field(default_factory=dict)
    attr_types: dict = field(default_factory=dict)
    base_resolved: dict = field(default_factory=dict, compare=False, repr=False)

    @property
    def path(self) -> str:
        return self.file.path


@dataclass
class RepoIndex:
    """Whole-repo index: ``files`` maps repo-relative path -> FileIndex."""

    root: str
    files: dict[str, FileIndex] = field(default_factory=dict)
    # OZ-011 (derived, not persisted): set by parser.resolve_references.
    refs_resolved: bool = field(default=False, compare=False, repr=False)
    inherit_edges: list = field(default_factory=list, compare=False, repr=False)  # (src_id, dst_id)
    resolve_stats: dict = field(default_factory=dict, compare=False, repr=False)

    def add(self, fi: FileIndex) -> None:
        self.files[fi.file.path] = fi

    def all_symbols(self) -> list[Symbol]:
        """All symbols, deterministic order (sorted path, then file order)."""
        return list(self.iter_symbols())

    def iter_symbols(self) -> Iterator[Symbol]:
        for p in sorted(self.files):
            yield from self.files[p].symbols

    def symbols_by_name(self) -> dict[str, list[Symbol]]:
        """Map simple ``name`` -> all symbols with that name (deterministic order)."""
        out: dict[str, list[Symbol]] = {}
        for s in self.iter_symbols():
            out.setdefault(s.name, []).append(s)
        return out

    def symbol_by_id(self) -> dict[str, Symbol]:
        return {s.id: s for s in self.iter_symbols()}


class Resolution(enum.IntEnum):
    """Detail level of a packed item. Larger value = more detail = more tokens:
    FULL (2, whole body) > SIGNATURE (1, header + docstring line) > NAME (0, just
    the name / path line). Compare with ``<``/``>``."""

    NAME = 0
    SIGNATURE = 1
    FULL = 2

    def lower(self) -> Optional["Resolution"]:
        return Resolution(self - 1) if self > Resolution.NAME else None

    def higher(self) -> Optional["Resolution"]:
        return Resolution(self + 1) if self < Resolution.FULL else None


@dataclass
class Candidate:
    """A rankable unit: one symbol (``symbol_id`` set) or one whole file
    (``symbol_id`` None, e.g. config/markdown or a symbol-less file).

    ``key``: unique id (symbol id, or the path for file candidates).
    ``score``: relevance, higher is better (>= 0). ``reasons``: human-readable
    explanation trail ("bm25:0.82 name match 'parse'", "pagerank:0.03").
    ``costs``/``texts``: per-resolution token cost and rendered text; a
    resolution may be absent if not available (packer must only use present keys).
    """

    key: str
    path: str
    symbol_id: Optional[str]
    score: float
    reasons: list[str] = field(default_factory=list)
    costs: dict[Resolution, int] = field(default_factory=dict)
    texts: dict[Resolution, str] = field(default_factory=dict)
    # Containment (OZ-004, optional, backward compatible): ``parent_key`` is the key
    # of the candidate whose FULL body already contains this one (e.g. the file
    # candidate for an inner symbol, or the class for a method). ``children`` lists
    # keys this candidate contains. The packer unions both directions; if a
    # container is packed at FULL, its contained candidates are not packed again.
    parent_key: Optional[str] = None
    children: list[str] = field(default_factory=list)

    def available(self) -> list[Resolution]:
        """Resolutions present in both costs and texts, ascending."""
        return sorted(r for r in self.costs if r in self.texts)


@dataclass
class PackResult:
    """Packer output. ``items``: chosen (candidate, resolution) pairs in render
    order. Invariant: ``used_tokens <= budget``. ``dropped``: candidates not
    included. ``stats``: free-form counters (candidates, upgrades, ...)."""

    items: list[tuple[Candidate, Resolution]] = field(default_factory=list)
    budget: int = 0
    used_tokens: int = 0
    dropped: list[Candidate] = field(default_factory=list)
    stats: dict = field(default_factory=dict)
