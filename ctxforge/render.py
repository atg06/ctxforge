"""Rendering of packed items into markdown / xml / json (OZ-005).

``render(items, fmt, meta)`` is a pure function: files are ordered by their best
score (descending), items inside a file by line number.  ``items`` is a list of
:class:`RenderItem`; build them from a :class:`~ctxforge.models.PackResult` with
:func:`items_from_pack`.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

from . import __version__
from .models import Candidate, RepoIndex, Resolution

FORMATS = ("markdown", "xml", "json")

ELLIPSIS = "\u2026"

_FENCE_LANG = {
    "python": "python", "javascript": "javascript", "typescript": "typescript", "tsx": "tsx",
    "go": "go", "rust": "rust", "java": "java", "c": "c", "cpp": "cpp", "ruby": "ruby",
    "csharp": "csharp", "php": "php", "kotlin": "kotlin", "swift": "swift",
    "markdown": "markdown", "json": "json", "yaml": "yaml", "toml": "toml",
}

_BAD_XML = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


@dataclass
class RenderItem:
    key: str
    path: str
    language: str
    resolution: Resolution
    text: str
    score: float = 0.0
    kind: str = "file"
    symbol_id: Optional[str] = None
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    tokens: int = 0
    reasons: list[str] = field(default_factory=list)

    @property
    def lines(self) -> Optional[str]:
        if self.start_line is None:
            return None
        if self.end_line is None or self.end_line == self.start_line:
            return str(self.start_line)
        return f"{self.start_line}-{self.end_line}"


@dataclass
class RenderMeta:
    query: Optional[str] = None
    budget: int = 0
    title: str = "ctxforge context"
    mode: str = "pack"   # "pack" | "map"


def _short_query(q: Optional[str], n: int = 80) -> str:
    q = " ".join((q or "").split())
    return q if len(q) <= n else q[: n - 1] + ELLIPSIS


def items_from_pack(index: RepoIndex, pairs: Iterable[tuple[Candidate, Resolution]]) -> list[RenderItem]:
    sym = index.symbol_by_id()
    out: list[RenderItem] = []
    for cand, res in pairs:
        fi = index.files.get(cand.path)
        lang = (fi.file.language or "") if fi else ""
        text = cand.texts.get(res, "")
        s = sym.get(cand.symbol_id) if cand.symbol_id else None
        if s is not None:
            it = RenderItem(cand.key, cand.path, lang, res, text, cand.score, s.kind, s.id,
                            s.start_line, s.end_line, cand.costs.get(res, 0), list(cand.reasons))
        else:
            n = len(fi.file.lines()) if (fi and res == Resolution.FULL) else None
            it = RenderItem(cand.key, cand.path, lang, res, text, cand.score, "file", None,
                            1 if n else None, n, cand.costs.get(res, 0), list(cand.reasons))
        out.append(it)
    return out


def _group(items: list[RenderItem]) -> list[tuple[str, str, list[RenderItem]]]:
    by: dict[str, list[RenderItem]] = {}
    for it in items:
        by.setdefault(it.path, []).append(it)
    files = []
    for path, its in by.items():
        its.sort(key=lambda i: (i.start_line if i.start_line is not None else 0,
                                -(i.end_line or 0), i.key))
        files.append((max(i.score for i in its), path, its))
    files.sort(key=lambda t: (-t[0], t[1]))
    return [(p, its[0].language, its) for _, p, its in files]


# ------------------------------------------------------------------ markdown

def _fence_for(text: str) -> str:
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    return "`" * max(3, longest + 1)


def _md_item(it: RenderItem) -> str:
    label = f"`{it.symbol_id.split('::', 1)[1]}`" if it.symbol_id else "(file overview)"
    lines = f"lines {it.lines}" if it.lines else None
    if it.resolution == Resolution.NAME:
        if not it.symbol_id:
            return f"- {it.path}\n"
        loc = f" (line {it.start_line})" if it.start_line else ""
        return f"- {it.kind} {label}{loc}\n"
    sig = it.resolution == Resolution.SIGNATURE and it.symbol_id
    tag = ", ".join(x for x in (lines, "signature" if sig else None) if x)
    body = it.text.rstrip("\n")
    if it.resolution == Resolution.SIGNATURE and it.symbol_id:
        indent = "    " if it.language == "python" else "  "
        body += f"\n{indent}{ELLIPSIS}"
    fence = _fence_for(body)
    lang = _FENCE_LANG.get(it.language, "") if (it.symbol_id or it.resolution == Resolution.FULL) else "text"
    head = f"### {label}" + (f" ({tag})" if tag else "")
    return f"{head}\n{fence}{lang}\n{body}\n{fence}\n"


def _render_markdown(items: list[RenderItem], meta: RenderMeta) -> str:
    head = [f"# {meta.title}", ""]
    sub = []
    if meta.query:
        sub.append(f"Query: {_short_query(meta.query)}")
    sub.append(f"Budget: {meta.budget} tokens")
    head.append(" | ".join(sub))
    out = ["\n".join(head) + "\n"]
    for path, _lang, its in _group(items):
        out.append(f"## {path}\n")
        names = [i for i in its if i.resolution == Resolution.NAME]
        rest = [i for i in its if i.resolution != Resolution.NAME]
        for it in rest:
            out.append(_md_item(it))
        if names:
            out.append("Also defined:\n" + "".join(_md_item(i) for i in names))
    return "\n".join(out)


# ----------------------------------------------------------------------- xml

def _cdata(text: str) -> str:
    text = _BAD_XML.sub("", text)
    return "<![CDATA[" + text.replace("]]>", "]]]]><![CDATA[>") + "]]>"


def _render_xml(items: list[RenderItem], meta: RenderMeta) -> str:
    from xml.sax.saxutils import quoteattr   # lazy: pulls in urllib.request (~20 ms)
    attrs = f" budget={quoteattr(str(meta.budget))}"
    if meta.query:
        attrs = f" query={quoteattr(_BAD_XML.sub('', _short_query(meta.query)))}" + attrs
    out = [f"<context{attrs}>"]
    for path, lang, its in _group(items):
        out.append(f"<file path={quoteattr(path)} language={quoteattr(lang or 'text')}>")
        for it in its:
            a = f' id={quoteattr(it.symbol_id or it.path)} kind={quoteattr(it.kind)}'
            if it.lines:
                a += f' lines={quoteattr(it.lines)}'
            a += f' resolution={quoteattr(it.resolution.name.lower())}'
            out.append(f"<symbol{a}>{_cdata(it.text)}</symbol>")
        out.append("</file>")
    out.append("</context>")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------- json

def _render_json(items: list[RenderItem], meta: RenderMeta) -> str:
    files = []
    for path, lang, its in _group(items):
        files.append({
            "path": path, "language": lang or None,
            "score": round(max(i.score for i in its), 6),
            "items": [{
                "id": i.symbol_id or i.path, "kind": i.kind,
                "lines": [i.start_line, i.end_line] if i.start_line is not None else None,
                "resolution": i.resolution.name.lower(), "score": round(i.score, 6),
                "tokens": i.tokens, "reasons": i.reasons, "text": i.text,
            } for i in its],
        })
    doc = {"ctxforge": __version__, "mode": meta.mode, "query": meta.query,
           "budget": meta.budget, "files": files}
    return json.dumps(doc, ensure_ascii=False, indent=1) + "\n"


def render(items: list[RenderItem], fmt: str = "markdown", meta: Optional[RenderMeta] = None) -> str:
    meta = meta or RenderMeta()
    if fmt == "markdown":
        return _render_markdown(items, meta)
    if fmt == "xml":
        return _render_xml(items, meta)
    if fmt == "json":
        return _render_json(items, meta)
    raise ValueError(f"unknown format {fmt!r}; choose one of {', '.join(FORMATS)}")
