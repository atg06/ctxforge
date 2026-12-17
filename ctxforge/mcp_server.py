"""Dependency-free MCP server over stdio (OZ-006).

JSON-RPC 2.0, one JSON message per line (newline-delimited). stdout carries
protocol messages only; diagnostics go to stderr.

    ctxforge mcp [--root PATH] [--no-live]
    python -m ctxforge.mcp_server [--root PATH] [--no-live]

By default the index is kept live (file watcher, see watch.LiveIndex); tools:
pack_context, repo_map, explain_selection, index_stats, find_symbol,
list_packages and (only with CTXFORGE_TRACE=1) trace_recent.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Callable, Optional

from . import __version__
from .api import SEMANTIC_MODES, Forge
from .render import FORMATS

SUPPORTED_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
LATEST_VERSION = "2025-06-18"
SERVER_NAME = "ctxforge"

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS, INTERNAL_ERROR = (
    -32700, -32600, -32601, -32602, -32603)


class ToolError(Exception):
    """Raised by tool handlers; becomes an ``isError: true`` tool result."""


class InvalidParams(Exception):
    """Malformed JSON-RPC params; becomes a -32602 error."""


# ----------------------------------------------------------------- schemas
_PATH = {"type": "string", "description":
         "Repository directory to analyse. Relative paths are resolved against the server root. "
         "Must be inside the server root. Omit to use the server root."}
_QUERY = {"type": "string", "description":
          "Natural-language task, question or keywords describing what you need context for "
          "(e.g. 'where is the retry logic for HTTP requests'). Drives relevance ranking."}
_FILES = {"type": "array", "items": {"type": "string"}, "description":
          "Repo-relative paths of files you are already working on; their neighbours "
          "(imports, callers) are ranked higher."}
_DIFF = {"type": "string", "description":
         "Either the literal string 'git' (use the working-tree git diff against HEAD, or against "
         "git_rev if given) or the text of a unified diff. Changed code and its dependencies are prioritised."}
_SEMANTIC = {"type": "string", "enum": list(SEMANTIC_MODES), "description":
             "Semantic search mode: 'auto' (default; offline built-in embedding plus code-synonym expansion), "
             "'off' (lexical only), 'builtin', or 'external' (fastembed / sentence-transformers if installed)."}
_PACKAGE = {"type": "string", "description":
            "Monorepo only: restrict results to this package (name or directory, see list_packages) "
            "and its direct internal dependencies."}
_BUDGET = {"type": "integer", "minimum": 1, "description":
           "Maximum number of tokens in the returned context (hard limit)."}

TOOLS: list[dict] = [
    {
        "name": "pack_context",
        "description": (
            "Build the most relevant code context for a task from a repository, fitted exactly into a "
            "token budget. Ranks symbols by query relevance and code-graph proximity to the given files/diff, "
            "including full bodies for the best matches and signatures only for the rest. Call this first when "
            "you need to understand unfamiliar code before editing it. Returns the packed context as text plus "
            "structured statistics."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": _PATH, "query": _QUERY, "files": _FILES, "diff": _DIFF,
                "semantic": _SEMANTIC, "package": _PACKAGE,
                "git_rev": {"type": "string", "description":
                            "Git revision to diff the working tree against (e.g. 'HEAD~3', 'main'). "
                            "Implies diff='git' when diff is not given."},
                "budget": dict(_BUDGET, default=8000),
                "format": {"type": "string", "enum": list(FORMATS), "default": "markdown",
                           "description": "Output format of the packed context."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "repo_map",
        "description": (
            "Get a compact, query-independent map of a repository: the globally most important files and "
            "symbols as signatures only (no bodies), ranked by code-graph centrality. Use it to orient yourself "
            "in a new codebase before asking for detailed context with pack_context."),
        "inputSchema": {
            "type": "object",
            "properties": {"path": _PATH, "budget": dict(_BUDGET, default=2000), "package": _PACKAGE},
            "additionalProperties": False,
        },
    },
    {
        "name": "explain_selection",
        "description": (
            "Explain why pack_context would select or skip items: returns a ranking table of the top candidate "
            "files/symbols with score, chosen resolution (full / signature / name / - for not selected), token "
            "cost and the reasons behind the score. Takes the same selectors as pack_context. Use it to debug "
            "or tune a query."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": _PATH, "query": _QUERY, "files": _FILES, "diff": _DIFF,
                "semantic": _SEMANTIC, "package": _PACKAGE,
                "budget": dict(_BUDGET, default=8000),
                "top": {"type": "integer", "minimum": 1, "default": 30,
                        "description": "Number of ranked rows to return."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "index_stats",
        "description": (
            "Return index statistics for a repository: file and symbol counts, languages, parser backend, "
            "tokenizer, cache usage and the most central symbols. Cheap way to check that a repository is "
            "indexed correctly."),
        "inputSchema": {
            "type": "object",
            "properties": {"path": _PATH},
            "additionalProperties": False,
        },
    },
    {
        "name": "find_symbol",
        "description": (
            "Fast symbol lookup: find functions, classes and other definitions by name (exact, prefix, "
            "substring, camelCase/snake_case parts) or by a natural-language description (semantic matching, "
            "e.g. 'sign in user' also finds authenticate_user). Returns file, line range, kind and signature "
            "without bodies. Use it to locate a definition before asking pack_context for details."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": _PATH,
                "name": {"type": "string", "description": "Symbol name or part of it (e.g. 'parse_config', 'ConfigParser.load')."},
                "query": {"type": "string", "description": "Natural-language description of the symbol you look for."},
                "kind": {"type": "string", "description":
                         "Only this kind: function, class, method, interface, struct, enum, const, type or module."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20,
                          "description": "Maximum number of results."},
                "semantic": _SEMANTIC, "package": _PACKAGE,
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_packages",
        "description": (
            "List the packages detected in a monorepo (npm, Python, Go, Cargo, Maven/Gradle, .NET, ...) with "
            "their directories, file counts and internal dependencies. Use the names with the 'package' "
            "parameter of the other tools."),
        "inputSchema": {
            "type": "object",
            "properties": {"path": _PATH},
            "additionalProperties": False,
        },
    },
]

TRACE_TOOL: dict = {
    "name": "trace_recent",
    "description": (
        "List the most recent context packs recorded by ctxforge (query, token usage, selected items), newest "
        "first. Only available when tracing is enabled (CTXFORGE_TRACE=1). Pass 'id' to see one trace in full "
        "including reasons and top dropped candidates."),
    "inputSchema": {
        "type": "object",
        "properties": {
            "path": _PATH,
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 10, "description": "Number of traces."},
            "id": {"type": "string", "description": "Trace id (or unique prefix) to show in full."},
        },
        "additionalProperties": False,
    },
}


def _log(msg: str) -> None:
    try:
        sys.stderr.write(f"ctxforge-mcp: {msg}\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ server
class McpServer:
    def __init__(self, root: Optional[str] = None, live: bool = True) -> None:
        self.root = os.path.realpath(os.path.abspath(root or os.getcwd()))
        self.live = live
        self._forges: dict[str, Forge] = {}
        self.initialized = False
        self.client_info: Optional[dict] = None
        self.protocol_version = LATEST_VERSION
        self._tools: dict[str, Callable[[dict], dict]] = {
            "pack_context": self._tool_pack_context,
            "repo_map": self._tool_repo_map,
            "explain_selection": self._tool_explain,
            "index_stats": self._tool_stats,
            "find_symbol": self._tool_find_symbol,
            "list_packages": self._tool_list_packages,
            "trace_recent": self._tool_trace_recent,
        }

    def tools(self) -> list[dict]:
        """Advertised tools; ``trace_recent`` only while tracing is enabled."""
        from .trace import tracing_enabled
        return TOOLS + ([TRACE_TOOL] if tracing_enabled() else [])

    def close(self) -> None:
        for f in self._forges.values():
            f.close()
        self._forges.clear()

    # ---------------------------------------------------------- helpers
    def resolve_path(self, path: Optional[str]) -> str:
        if path is None or path == "":
            return self.root
        if not isinstance(path, str):
            raise ToolError("'path' must be a string")
        cand = path if os.path.isabs(path) else os.path.join(self.root, path)
        real = os.path.realpath(cand)
        try:
            inside = os.path.commonpath([self.root, real]) == self.root
        except ValueError:  # different drives on Windows
            inside = False
        if not inside:
            raise ToolError(f"path is outside the server root: {path}")
        if not os.path.isdir(real):
            raise ToolError(f"not a directory: {path}")
        return real

    def forge(self, path: Optional[str]) -> Forge:
        real = self.resolve_path(path)
        f = self._forges.get(real)
        if f is None:
            f = Forge(real, live=self.live)
            f.trace_source = "mcp"
            self._forges[real] = f
            f.index()
        elif not f.live:
            f.index(refresh=True)  # cheap with the incremental cache; picks up edits
        else:
            f.sync()               # live: edits made a moment ago are visible immediately
        return f

    @staticmethod
    def _opt_str(args: dict, key: str) -> Optional[str]:
        v = args.get(key)
        if v is None:
            return None
        if not isinstance(v, str):
            raise ToolError(f"'{key}' must be a string")
        return v

    @staticmethod
    def _opt_int(args: dict, key: str, default: int) -> int:
        v = args.get(key)
        if v is None:
            return default
        if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
            raise ToolError(f"'{key}' must be a positive integer")
        return v

    @staticmethod
    def _guard(fn):
        try:
            return fn()
        except ValueError as e:   # bad package / semantic value
            raise ToolError(str(e))

    def _semantic(self, args: dict) -> Optional[str]:
        v = self._opt_str(args, "semantic")
        if v is not None and v not in SEMANTIC_MODES:
            raise ToolError(f"'semantic' must be one of: {', '.join(SEMANTIC_MODES)}")
        return v

    @staticmethod
    def _files(args: dict) -> Optional[list[str]]:
        v = args.get("files")
        if v is None:
            return None
        if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
            raise ToolError("'files' must be an array of strings")
        return v

    @staticmethod
    def _text(text: str, structured: Optional[dict] = None) -> dict:
        res: dict[str, Any] = {"content": [{"type": "text", "text": text}], "isError": False}
        if structured is not None:
            res["structuredContent"] = structured
        return res

    # ------------------------------------------------------------ tools
    def _tool_pack_context(self, a: dict) -> dict:
        fmt = self._opt_str(a, "format") or "markdown"
        if fmt not in FORMATS:
            raise ToolError(f"'format' must be one of: {', '.join(FORMATS)}")
        budget = self._opt_int(a, "budget", 8000)
        diff = self._opt_str(a, "diff")
        rev = self._opt_str(a, "git_rev")
        if rev:
            if diff in (None, "", "git"):
                diff = f"git:{rev}"
        forge = self.forge(a.get("path"))
        out = self._guard(lambda: forge.pack(
            query=self._opt_str(a, "query"), files=self._files(a), diff=diff, budget=budget, format=fmt,
            semantic=self._semantic(a), package=self._opt_str(a, "package"), source="mcp"))
        s = out.result.stats
        structured = {
            "root": forge.root, "format": fmt, "tokens": out.tokens, "budget": budget,
            "usage_ratio": round(out.tokens / budget, 4) if budget else 0.0,
            "candidates": s.get("candidates", 0), "selected": s.get("selected", 0),
            "dropped": s.get("dropped", 0), "resolutions": s.get("resolutions", {}),
            "files_indexed": forge.info.files,
        }
        if forge.last_trace_id:
            structured["trace_id"] = forge.last_trace_id
        return self._text(out.text, structured)

    def _tool_repo_map(self, a: dict) -> dict:
        budget = self._opt_int(a, "budget", 2000)
        forge = self.forge(a.get("path"))
        out = self._guard(lambda: forge.repo_map(budget, "markdown", package=self._opt_str(a, "package"),
                                                 source="mcp"))
        s = out.result.stats
        return self._text(out.text, {
            "root": forge.root, "tokens": out.tokens, "budget": budget,
            "selected": s.get("selected", 0), "candidates": s.get("candidates", 0),
            "files_indexed": forge.info.files})

    def _tool_explain(self, a: dict) -> dict:
        budget = self._opt_int(a, "budget", 8000)
        top = self._opt_int(a, "top", 30)
        forge = self.forge(a.get("path"))
        rows = self._guard(lambda: forge.explain(
            query=self._opt_str(a, "query"), files=self._files(a), diff=self._opt_str(a, "diff"),
            budget=budget, top=top, semantic=self._semantic(a), package=self._opt_str(a, "package"),
            source="mcp"))
        lines = ["| Rank | Score | Resolution | Tokens | Key | Reasons |",
                 "|---:|---:|---|---:|---|---|"]
        for r in rows:
            why = "; ".join(r.reasons[:3]).replace("|", "\\|").replace("\n", " ")
            lines.append(f"| {r.rank} | {r.score:.4f} | {r.resolution} | {r.tokens} | `{r.key}` | {why} |")
        structured = {"rows": [{"rank": r.rank, "key": r.key, "score": round(r.score, 6),
                                "resolution": r.resolution, "tokens": r.tokens,
                                "reasons": list(r.reasons)} for r in rows]}
        return self._text("\n".join(lines) + "\n", structured)

    def _tool_stats(self, a: dict) -> dict:
        forge = self.forge(a.get("path"))
        st = forge.stats()
        return self._text(json.dumps(st, indent=1, ensure_ascii=False), st)

    def _tool_find_symbol(self, a: dict) -> dict:
        import re as _re
        name = (self._opt_str(a, "name") or "").strip()
        query = (self._opt_str(a, "query") or "").strip()
        if not name and not query:
            raise ToolError("provide 'name' or 'query'")
        kind = self._opt_str(a, "kind")
        limit = min(self._opt_int(a, "limit", 20), 200)
        forge = self.forge(a.get("path"))
        idx = forge.index()
        pkg = self._opt_str(a, "package")
        pm = forge.packages()
        if pkg:
            try:
                tgt = pm.resolve_name(pkg)
            except ValueError as e:
                raise ToolError(str(e))
            if tgt is None:
                raise ToolError(f"unknown package {pkg!r}")
            allowed = {tgt.name, *tgt.deps}
        else:
            allowed = None
        words = lambda t: [w.lower() for w in _re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", t)]  # noqa: E731
        scored: dict[str, tuple[float, str]] = {}
        nl = name.lower()
        nparts = words(name.split(".")[-1]) if name else []
        for s in idx.iter_symbols():
            if kind and s.kind != kind:
                continue
            if allowed is not None:
                pk = pm.package_of(s.path)
                if pk is None or pk.name not in allowed:
                    continue
            if not name:
                continue
            ln, lq = s.name.lower(), s.qualname.lower()
            sc, why = 0.0, ""
            if s.name == name or s.qualname == name:
                sc, why = 100.0, "exact name"
            elif ln == nl or lq == nl:
                sc, why = 90.0, "name (case-insensitive)"
            elif ln.startswith(nl) or lq.startswith(nl):
                sc, why = 70.0 - min(20, len(ln) - len(nl)) * 0.5, "name prefix"
            elif nl in ln or nl in lq:
                sc, why = 50.0 - min(20, len(ln) - len(nl)) * 0.5, "name contains"
            elif nparts:
                sp = set(words(s.name))
                hit = sum(1 for w in nparts if w in sp)
                if hit and hit == len(nparts):
                    sc, why = 40.0, "all name parts"
                elif hit:
                    sc, why = 20.0 * hit / len(nparts), "some name parts"
            if sc:
                scored[s.id] = (sc, why)
        sem_note = None
        text_q = query or name
        if text_q and (query or len(scored) < limit):
            try:
                ranked = forge.rank(text_q, config=forge._prepare_config(
                    None, 8000, self._semantic(a), pkg))
            except ValueError as e:
                raise ToolError(str(e))
            symbols = idx.symbol_by_id()
            top = ranked[0].score if ranked else 0.0
            for r in ranked:
                if r.key not in symbols:
                    continue
                s = symbols[r.key]
                if kind and s.kind != kind:
                    continue
                # keep only genuine relevance hits (not purely structural / graph-flow noise)
                if r.key not in scored and not any(x.startswith(("semantic", "BM25", "synonym", "name match"))
                                                   for x in r.reasons):
                    continue
                if allowed is not None:
                    pk = pm.package_of(s.path)
                    if pk is None or pk.name not in allowed:
                        continue
                base = 10.0 * (r.score / top) if top > 0 else 0.0
                prev = scored.get(r.key)
                if prev is None:
                    why = next((x for x in r.reasons if x.startswith(("semantic", "name match", "bm25"))), "relevance")
                    scored[r.key] = (base + (0 if query else -5), why if len(why) < 90 else why[:87] + "...")
                else:
                    scored[r.key] = (prev[0] + base * 0.1, prev[1])
            sem_note = f"semantic: {forge.semantic if not a.get('semantic') else a.get('semantic')}"
        symbols = idx.symbol_by_id()
        order = sorted(scored.items(), key=lambda kv: (-kv[1][0], kv[0]))[:limit]
        results = []
        for key, (sc, why) in order:
            s = symbols[key]
            results.append({"id": s.id, "name": s.name, "qualname": s.qualname, "kind": s.kind, "path": s.path,
                            "lines": [s.start_line, s.end_line], "signature": s.signature,
                            "score": round(sc, 3), "match": why})
        lines = [f"{len(results)} symbol(s)" + (f" ({sem_note})" if sem_note else "")]
        for r in results:
            sig = r["signature"].strip().splitlines()[0] if r["signature"].strip() else r["name"]
            lines.append(f"- `{r['id']}` ({r['kind']}, lines {r['lines'][0]}-{r['lines'][1]}) {sig}  [{r['match']}]")
        return self._text("\n".join(lines) + "\n", {"results": results, "count": len(results)})

    def _tool_list_packages(self, a: dict) -> dict:
        forge = self.forge(a.get("path"))
        pm = forge.packages()
        idx = forge.index()
        counts: dict[str, int] = {}
        for f in idx.files:
            pk = pm.package_of(f)
            if pk is not None:
                counts[pk.name] = counts.get(pk.name, 0) + 1
        pkgs = [{"name": p.name, "dir": p.root_dir or ".", "kind": p.kind, "manifest": p.manifest,
                 "files": counts.get(p.name, 0), "deps": list(p.deps), "dependents": pm.dependents_of(p.name)}
                for p in pm.packages]
        lines = [f"{len(pkgs)} package(s)" + (" (monorepo)" if pm.is_monorepo else "")]
        for p in pkgs:
            dep = f" -> {', '.join(p['deps'])}" if p["deps"] else ""
            lines.append(f"- {p['name']} [{p['kind']}] {p['dir']} ({p['files']} files){dep}")
        return self._text("\n".join(lines) + "\n", {"monorepo": pm.is_monorepo, "packages": pkgs})

    def _tool_trace_recent(self, a: dict) -> dict:
        from . import trace as T
        if not T.tracing_enabled():
            raise ToolError("tracing is disabled; set CTXFORGE_TRACE=1 to record context packs")
        store = T.TraceStore(self.resolve_path(a.get("path")), enabled=True)
        tid = self._opt_str(a, "id")
        if tid:
            t = store.get_trace(tid)
            if t is None:
                raise ToolError(f"trace not found: {tid}")
            return self._text(T.format_trace(t) + "\n", {"trace": t})
        limit = min(self._opt_int(a, "limit", 10), 100)
        rows = store.list_traces(limit=limit)
        lines = [f"{len(rows)} trace(s), newest first"]
        for r in rows:
            lines.append(f"- {r['id']} [{r.get('source')}] {r.get('used_tokens')}/{r.get('budget')} tokens"
                         f" query={r.get('query')!r}")
        slim = [{k: r.get(k) for k in ("id", "ts", "source", "query", "budget", "used_tokens", "format")}
                | {"selected": len(r.get("items", []))} for r in rows]
        return self._text("\n".join(lines) + "\n", {"traces": slim})

    # --------------------------------------------------------- dispatch
    def call_tool(self, params: Any) -> dict:
        if not isinstance(params, dict):
            raise InvalidParams("params must be an object")
        name = params.get("name")
        if not isinstance(name, str):
            raise InvalidParams("params.name must be a string")
        handler = self._tools.get(name)
        if handler is None:
            raise InvalidParams(f"unknown tool: {name}")
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(args, dict):
            raise InvalidParams("params.arguments must be an object")
        try:
            return handler(args)
        except ToolError as e:
            return {"content": [{"type": "text", "text": str(e)}], "isError": True}
        except Exception as e:  # noqa: BLE001 - tool failures are results, not protocol errors
            _log(f"tool {name} failed: {type(e).__name__}: {e}")
            return {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}

    def initialize(self, params: Any) -> dict:
        if not isinstance(params, dict):
            raise InvalidParams("params must be an object")
        req = params.get("protocolVersion")
        if not isinstance(req, str):
            raise InvalidParams("params.protocolVersion must be a string")
        self.protocol_version = req if req in SUPPORTED_VERSIONS else LATEST_VERSION
        ci = params.get("clientInfo")
        self.client_info = ci if isinstance(ci, dict) else None
        return {"protocolVersion": self.protocol_version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": __version__}}

    def handle(self, msg: Any) -> Optional[dict]:
        """Process one decoded JSON-RPC message; return a response dict or None."""
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return _err(None, INVALID_REQUEST, "Invalid Request")
        method = msg.get("method")
        has_id = "id" in msg
        rid = msg.get("id")
        if not isinstance(method, str):
            if has_id and ("result" in msg or "error" in msg):
                return None  # a response from the client; nothing to do
            return _err(rid if has_id else None, INVALID_REQUEST, "Invalid Request")
        if not has_id:  # notification: never answer
            if method == "notifications/initialized":
                self.initialized = True
            return None
        if isinstance(rid, bool) or not isinstance(rid, (str, int, float)):
            return _err(None, INVALID_REQUEST, "Invalid Request: bad id")
        params = msg.get("params")
        try:
            if method == "initialize":
                result = self.initialize(params)
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": self.tools()}
            elif method == "tools/call":
                result = self.call_tool(params)
            else:
                return _err(rid, METHOD_NOT_FOUND, f"Method not found: {method}")
        except InvalidParams as e:
            return _err(rid, INVALID_PARAMS, f"Invalid params: {e}")
        except Exception as e:  # noqa: BLE001
            _log(f"internal error in {method}: {type(e).__name__}: {e}")
            return _err(rid, INTERNAL_ERROR, f"Internal error: {type(e).__name__}: {e}")
        return {"jsonrpc": "2.0", "id": rid, "result": result}

    def handle_line(self, line: str) -> Optional[str]:
        """Decode one line, dispatch, and return the encoded response line (or None)."""
        line = line.strip()
        if not line:
            return None
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):
            return _dumps(_err(None, PARSE_ERROR, "Parse error"))
        if isinstance(msg, list):  # batch (legacy); answer each request
            if not msg:
                return _dumps(_err(None, INVALID_REQUEST, "Invalid Request"))
            out = [r for r in (self.handle(m) for m in msg) if r is not None]
            return _dumps(out) if out else None
        resp = self.handle(msg)
        return _dumps(resp) if resp is not None else None

    def serve(self, stdin=None, stdout=None) -> int:
        stdin = stdin or sys.stdin.buffer
        stdout = stdout or sys.stdout.buffer
        _log(f"serving {self.root} (protocol {LATEST_VERSION})")
        while True:
            raw = stdin.readline()
            if not raw:
                break
            try:
                line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
            except UnicodeDecodeError:
                resp: Optional[str] = _dumps(_err(None, PARSE_ERROR, "Parse error"))
            else:
                resp = self.handle_line(line)
            if resp is not None:
                data = resp.encode("utf-8") + b"\n"
                try:
                    stdout.write(data)
                    stdout.flush()
                except BrokenPipeError:
                    break
        return 0


def _err(rid: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=True, separators=(",", ":"))


def run(root: Optional[str] = None, live: bool = True) -> int:
    root = root or os.getcwd()
    if not os.path.isdir(root):
        _log(f"error: root is not a directory: {root}")
        return 1
    srv = McpServer(root, live=live)
    try:
        return srv.serve()
    except KeyboardInterrupt:
        return 130
    finally:
        srv.close()


def main(argv: Optional[list[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="ctxforge-mcp", description="ctxforge MCP server (stdio).")
    p.add_argument("--root", default=None, help="repository root served (default: current directory)")
    p.add_argument("--live", dest="live", action="store_true", default=True,
                   help="keep a live, watcher-updated index (default)")
    p.add_argument("--no-live", dest="live", action="store_false", help="re-scan on every tool call")
    args = p.parse_args(argv)
    return run(args.root, live=args.live)


if __name__ == "__main__":
    raise SystemExit(main())
