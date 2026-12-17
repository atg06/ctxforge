"""Command line interface (OZ-005). Dependency-free (argparse).

Exit codes: 0 ok, 1 runtime error, 2 usage error.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from typing import Optional, Sequence

from . import __version__
from .api import Forge, PackOutput
from .rank import GitError
from .render import FORMATS
from .tokens import TokenizerUnavailable


def _positive(s: str) -> int:
    try:
        v = int(s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid integer: {s!r}")
    if v <= 0:
        raise argparse.ArgumentTypeError("must be a positive integer")
    return v


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ctxforge",
        description="Query-aware, token-budgeted context packer for LLMs.")
    p.add_argument("--version", action="version", version=f"ctxforge {__version__}")
    sub = p.add_subparsers(dest="command", metavar="COMMAND")

    def common(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("path", nargs="?", default=".", metavar="PATH", help="repository root (default: .)")
        sp.add_argument("--no-cache", action="store_true", help="do not read/write .ctxforge/index.sqlite")
        sp.add_argument("--backend", choices=("regex", "treesitter"), default=None, help="parser backend")
        sp.add_argument("--tokenizer", default="auto", metavar="NAME",
                        help="auto | approx | cl100k_base | o200k_base (default: auto)")

    def selectors(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("-q", "--query", help="task description / question to rank for")
        sp.add_argument("--diff", nargs="?", const="", default=None, metavar="REV",
                        help="seed from `git diff` (working tree vs REV, default HEAD)")
        sp.add_argument("--diff-file", metavar="FILE", help="seed from a unified diff file ('-' = stdin)")
        sp.add_argument("--files", nargs="+", metavar="FILE", help="seed from these files")

    def ranking(sp: argparse.ArgumentParser) -> None:
        sp.add_argument("--semantic", choices=("auto", "off", "builtin", "external"), default="auto",
                        help="semantic search: auto (offline built-in model + synonyms), off, builtin, "
                             "external (fastembed / sentence-transformers if installed) (default: auto)")
        sp.add_argument("--embed-model", metavar="NAME", default=None,
                        help="external embedding model name (with --semantic external)")
        sp.add_argument("--package", metavar="NAME", default=None,
                        help="monorepo: keep only this package (name, name@kind or directory) and its direct dependencies")
        sp.add_argument("--trace", action="store_true",
                        help="record this run in .ctxforge/traces (see `ctxforge trace`)")

    pk = sub.add_parser("pack", help="pack the most relevant context into a token budget")
    common(pk)
    selectors(pk)
    ranking(pk)
    pk.add_argument("-b", "--budget", type=_positive, default=8000, help="token budget (default: 8000)")
    pk.add_argument("-f", "--format", choices=FORMATS, default="markdown")
    pk.add_argument("-o", "--output", metavar="FILE", help="write output to FILE instead of stdout")

    mp = sub.add_parser("map", help="global importance map (signatures only, no query)")
    common(mp)
    ranking(mp)
    mp.add_argument("-b", "--budget", type=_positive, default=2000, help="token budget (default: 2000)")
    mp.add_argument("-f", "--format", choices=FORMATS, default="markdown")
    mp.add_argument("-o", "--output", metavar="FILE")

    ex = sub.add_parser("explain", help="show why items are (not) selected")
    common(ex)
    selectors(ex)
    ranking(ex)
    ex.add_argument("-f", "--format", choices=("text", "json"), default="text",
                    help="text table (default) or json (all candidates; unselected rows have resolution null)")
    ex.add_argument("-b", "--budget", type=_positive, default=8000)
    ex.add_argument("--top", type=_positive, default=30, help="rows to show (default: 30)")

    st = sub.add_parser("stats", help="index statistics")
    common(st)
    st.add_argument("--json", action="store_true", help="machine readable output")

    mc = sub.add_parser("mcp", help="run the MCP server over stdio")
    mc.add_argument("--root", default=None, metavar="PATH",
                    help="repository root the server may access (default: current directory)")
    mc.add_argument("--live", dest="live", action="store_true", default=True,
                    help="keep a live, watcher-updated index (default)")
    mc.add_argument("--no-live", dest="live", action="store_false",
                    help="re-scan on every tool call instead of watching files")

    wt = sub.add_parser("watch", help="keep the index warm and report file changes (Ctrl-C to stop)")
    wt.add_argument("path", nargs="?", default=".", metavar="PATH", help="repository root (default: .)")
    wt.add_argument("--backend", choices=("regex", "treesitter"), default=None, help="parser backend")
    wt.add_argument("--interval", type=float, default=0.5, metavar="SEC", help="poll interval (default: 0.5)")
    wt.add_argument("--debounce", type=float, default=0.3, metavar="SEC", help="quiet time before re-indexing (default: 0.3)")
    wt.add_argument("--serve-mcp", action="store_true",
                    help="also serve MCP over stdio from this process, using the live index")

    bn = sub.add_parser("bench", help="run a retrieval benchmark (recall@k, MRR, nDCG, budget coverage)")
    bn.add_argument("cases", metavar="CASES", help="cases.jsonl")
    bn.add_argument("--ablation", action="store_true", help="compare hybrid / bm25 / ppr / struct variants")
    bn.add_argument("--json", metavar="OUT", help="write the JSON report to OUT")
    bn.add_argument("--md", metavar="OUT", help="write the markdown report to OUT")
    bn.add_argument("--validate", action="store_true", help="only check that every gold key exists in the index")
    bn.add_argument("--budget", type=_positive, default=4000, help="pack budget per case (default: 4000)")
    bn.add_argument("--file-match", choices=("any", "exact"), default="any")

    tr = sub.add_parser("trace", help="inspect recorded context traces (opt-in: CTXFORGE_TRACE=1 or --trace)")
    tr.add_argument("--root", default=".", metavar="PATH", help="repository root (default: .)")
    tsub = tr.add_subparsers(dest="trace_command", metavar="ACTION")
    tl = tsub.add_parser("list", help="list recent traces, newest first")
    tl.add_argument("--limit", type=int, default=20, metavar="N", help="max rows (default: 20, 0 = all)")
    tl.add_argument("--since", default=None, metavar="WHEN", help="ISO time or 7d / 12h / 30m")
    tl.add_argument("--source", choices=("cli", "mcp", "api", "vscode"), default=None)
    tl.add_argument("--json", action="store_true")
    ts = tsub.add_parser("show", help="show one trace (id or unique prefix)")
    ts.add_argument("id")
    ts.add_argument("--json", action="store_true")
    td = tsub.add_parser("diff", help="compare two traces (A = before, B = after)")
    td.add_argument("a")
    td.add_argument("b")
    td.add_argument("--json", action="store_true")
    tw = tsub.add_parser("why", help="explain why KEY was (not) in a trace")
    tw.add_argument("id")
    tw.add_argument("key", metavar="KEY")
    tw.add_argument("--json", action="store_true")
    tp = tsub.add_parser("prune", help="delete old trace files")
    tp.add_argument("--max-days", type=int, default=30)
    tp.add_argument("--max-mb", type=float, default=50.0)

    ix = sub.add_parser("index", help="export / import / inspect a shareable index bundle")
    ix.add_argument("--root", default=".", metavar="PATH", help="repository root (default: .)")
    isub = ix.add_subparsers(dest="index_command", metavar="ACTION")
    ie = isub.add_parser("export", help="write the index of the repository to OUT (.ctxbundle)")
    ie.add_argument("out", metavar="OUT")
    ie.add_argument("--backend", choices=("regex", "treesitter"), default=None)
    ii = isub.add_parser("import", help="load a bundle into the repository's index cache")
    ii.add_argument("bundle", metavar="BUNDLE")
    ii.add_argument("--no-verify", action="store_true", help="skip the content checksum")
    inf = isub.add_parser("info", help="show bundle metadata")
    inf.add_argument("bundle", metavar="BUNDLE")
    inf.add_argument("--json", action="store_true")

    pg = sub.add_parser("packages", help="detected monorepo packages and their dependency graph")
    pg.add_argument("path", nargs="?", default=".", metavar="PATH", help="repository root (default: .)")
    pg.add_argument("--json", action="store_true", help="machine readable output")
    pg.add_argument("--no-cache", action="store_true")
    pg.add_argument("--backend", choices=("regex", "treesitter"), default=None)
    return p


def _bad_path_msg(p: str) -> str:
    msg = f"path not found or not a directory: {p}"
    if os.name != "nt" and re.match(r"^[A-Za-z]:[\\/]", str(p)):
        msg += " (Windows-style drive path on a non-Windows system; use a POSIX path, e.g. /mnt/c/...)"
    return msg


class CliError(Exception):
    def __init__(self, msg: str, code: int = 1) -> None:
        super().__init__(msg)
        self.code = code


def _write_stdout(text: str) -> None:
    buf = getattr(sys.stdout, "buffer", None)
    if buf is not None:
        buf.write(text.encode("utf-8"))
        buf.flush()
    else:
        sys.stdout.write(text)
        sys.stdout.flush()


def _emit(text: str, output: Optional[str]) -> None:
    if output:
        try:
            with open(output, "w", encoding="utf-8", newline="") as fh:
                fh.write(text)
        except OSError as e:
            raise CliError(f"cannot write {output}: {e.strerror or e}")
    else:
        _write_stdout(text)


def _forge(a: argparse.Namespace) -> Forge:
    try:
        f = Forge(a.path, backend=a.backend, tokenizer=getattr(a, "tokenizer", "auto"),
                  use_cache=not a.no_cache, semantic=getattr(a, "semantic", "auto"),
                  embed_model=getattr(a, "embed_model", None),
                  trace=True if getattr(a, "trace", False) else None)
        src = os.environ.get("CTXFORGE_SOURCE", "").strip().lower()
        f.trace_source = src if src in ("vscode", "api") else "cli"
        return f
    except NotADirectoryError:
        raise CliError(_bad_path_msg(a.path))
    except TokenizerUnavailable as e:
        raise CliError(str(e))
    except ValueError as e:
        raise CliError(str(e), 2)


def _diff_arg(a: argparse.Namespace):
    if getattr(a, "diff_file", None):
        if a.diff is not None:
            raise CliError("use either --diff or --diff-file, not both", 2)
        try:
            if a.diff_file == "-":
                buf = getattr(sys.stdin, "buffer", None)   # locale codec on Windows != utf-8
                return buf.read().decode("utf-8", errors="replace") if buf is not None else sys.stdin.read()
            with open(a.diff_file, encoding="utf-8", errors="replace") as fh:
                return fh.read()
        except OSError as e:
            raise CliError(f"cannot read diff file {a.diff_file}: {e.strerror or e}")
    if a.diff is None:
        return None
    return "git" if a.diff == "" else f"git:{a.diff}"


def _summary(out: PackOutput, forge: Forge, seconds: float) -> str:
    r, s, i = out.result, out.result.stats, forge.info
    dist = s.get("resolutions", {})
    pct = 100.0 * out.tokens / r.budget if r.budget else 0.0
    cache = ("off" if not forge.use_cache else
             f"{i.cache_hits} hit / {i.cache_misses} miss" if i.cache_used else "unavailable")
    return (f"ctxforge: {out.tokens}/{r.budget} tokens ({pct:.1f}%) | "
            f"{s.get('selected', 0)} selected of {s.get('candidates', 0)} candidates "
            f"(full {dist.get('FULL', 0)}, signature {dist.get('SIGNATURE', 0)}, name {dist.get('NAME', 0)}) | "
            f"{i.files} files indexed, cache: {cache} | {seconds:.2f}s\n")


def _cmd_pack(a: argparse.Namespace, map_mode: bool = False) -> int:
    t0 = time.perf_counter()
    forge = _forge(a)
    try:
        if map_mode:
            out = forge.repo_map(a.budget, a.format, package=a.package)
        else:
            if not (a.query or a.files or a.diff is not None or a.diff_file):
                sys.stderr.write("ctxforge: note: no --query/--diff/--files given; "
                                 "ranking by global importance only\n")
            if a.files:
                known = forge.index().files
                for f in forge._norm_files(a.files) or []:
                    if f.removeprefix("./") not in known:
                        sys.stderr.write(f"ctxforge: warning: --files entry not in index: {f}\n")
            out = forge.pack(query=a.query, files=a.files, diff=_diff_arg(a),
                             budget=a.budget, format=a.format, package=a.package)
    except GitError as e:
        raise CliError(str(e))
    except ValueError as e:
        raise CliError(str(e), 2)
    _emit(out.text, a.output)
    sys.stderr.write(_summary(out, forge, time.perf_counter() - t0))
    if forge.last_trace_id:
        sys.stderr.write(f"ctxforge: trace: {forge.last_trace_id}\n")
    if out.result.stats.get("header_exceeds_budget"):
        sys.stderr.write("ctxforge: warning: budget is too small even for the header; output is empty\n")
    return 0


def _cmd_explain(a: argparse.Namespace) -> int:
    forge = _forge(a)
    try:
        res = forge.explain(query=a.query, files=a.files, diff=_diff_arg(a), budget=a.budget, top=a.top,
                            package=a.package, as_dict=a.format == "json")
    except GitError as e:
        raise CliError(str(e))
    except ValueError as e:
        raise CliError(str(e), 2)
    if a.format == "json":
        _write_stdout(json.dumps(res, indent=1, ensure_ascii=False) + "\n")
        return 0
    lines = [f"{'RANK':>4}  {'SCORE':>7}  {'RESOLUTION':<10}  {'TOKENS':>6}  KEY / REASONS"]
    for r in res:
        lines.append(f"{r.rank:>4}  {r.score:>7.4f}  {r.resolution:<10}  {r.tokens:>6}  {r.key}")
        for why in r.reasons[:2]:
            lines.append(f"{'':>4}  {'':>7}  {'':<10}  {'':>6}    - {why}")
    _write_stdout("\n".join(lines) + "\n")
    if forge.last_trace_id:
        sys.stderr.write(f"ctxforge: trace: {forge.last_trace_id}\n")
    return 0


def _cmd_stats(a: argparse.Namespace) -> int:
    forge = _forge(a)
    st = forge.stats()
    if a.json:
        _write_stdout(json.dumps(st, indent=1, ensure_ascii=False) + "\n")
        return 0
    c = st["cache"]
    cache = ("disabled" if not c["enabled"] else
             f"{c['hits']} hit / {c['misses']} miss / {c['removed']} removed"
             + (" (rebuilt)" if c["rebuilt"] else "") if c["used"] else
             f"unavailable ({c['error']})")
    out = [f"root:       {st['root']}",
           f"files:      {st['files']}",
           f"symbols:    {st['symbols']}",
           f"backend:    {st['backend']}   tokenizer: {st['tokenizer']}",
           f"cache:      {cache}",
           f"timing:     scan {st['timing_ms']['scan']} ms, index {st['timing_ms']['index']} ms",
           f"packages:   {st['packages']['count']}" + (" (monorepo)" if st["packages"]["monorepo"] else ""),
           f"references: {st['references']['resolved']}/{st['references']['total']} resolved "
           f"({100 * st['references']['ratio']:.1f}%), {st['references']['external']} external",
           f"embedding:  {st['semantic']['active']} (mode {st['semantic']['mode']}, "
           f"built-in backend {st['semantic']['builtin_backend']}, "
           f"external packages: {', '.join(st['semantic']['external_packages']) or 'none'})",
           "languages:"]
    for lang, d in st["languages"].items():
        out.append(f"  {lang:<12} {d['files']:>5} files {d['symbols']:>6} symbols")
    out.append("most central symbols:")
    for i, x in enumerate(st["most_central"], 1):
        out.append(f"  {i:>2}. {x['id']}  ({x['score']})")
    _write_stdout("\n".join(out) + "\n")
    return 0


def _cmd_packages(a: argparse.Namespace) -> int:
    forge = _forge(a)
    pm = forge.packages()
    if a.json:
        data = {"monorepo": pm.is_monorepo, "packages": [
            {"name": p.name, "dir": p.root_dir, "manifest": p.manifest, "kind": p.kind,
             "deps": list(p.deps), "dependents": pm.dependents_of(p.name),
             "files": sum(1 for f in forge.index().files if pm.package_of(f) is p)}
            for p in pm.packages], "graph": pm.graph()}
        _write_stdout(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
        return 0
    if not len(pm):
        _write_stdout("no packages detected\n")
        return 0
    counts: dict = {}
    for f in forge.index().files:
        pk = pm.package_of(f)
        if pk is not None:
            counts[pk.name] = counts.get(pk.name, 0) + 1
    out = [f"{len(pm)} package(s) detected" + (" (monorepo)" if pm.is_monorepo else ""), "",
           f"{'NAME':<28} {'KIND':<8} {'FILES':>5}  DIRECTORY"]
    for p in pm.packages:
        out.append(f"{p.name:<28} {p.kind:<8} {counts.get(p.name, 0):>5}  {p.root_dir or '.'}")
    out += ["", "dependencies (internal):"]
    graph = pm.graph()
    linked = False
    for name, deps in graph.items():
        if deps:
            linked = True
            out.append(f"  {name} -> {', '.join(deps)}")
    if not linked:
        out.append("  (none)")
    _write_stdout("\n".join(out) + "\n")
    return 0


def _cmd_watch(a: argparse.Namespace) -> int:
    import threading
    forge = None
    try:
        forge = Forge(a.path, backend=a.backend, live=True)
    except NotADirectoryError:
        raise CliError(_bad_path_msg(a.path))
    from .watch import LiveIndex
    t0 = time.perf_counter()
    li = LiveIndex(forge.root, backend=a.backend, interval=a.interval, debounce=a.debounce).start()
    forge._live = li
    forge.index()

    def log(msg: str) -> None:
        sys.stderr.write(f"ctxforge: watch: {msg}\n")
        sys.stderr.flush()

    def counts() -> str:
        ix = forge.index()
        return f"{len(ix.files)} files, {sum(len(f.symbols) for f in ix.files.values())} symbols"
    log(f"watching {forge.root} ({counts()}, indexed in {time.perf_counter() - t0:.2f}s)")
    stop = threading.Event()

    def report() -> None:
        seen = li.version
        while not stop.is_set():
            if li.wait_for_version(seen + 1, timeout=0.25):
                seen = li.version
                cs = li.last_changes
                head = (f"+{len(cs.added)} ~{len(cs.modified)} -{len(cs.removed)}" if cs else "changed")
                names = ", ".join((cs.paths if cs else [])[:5]) if cs else ""
                log(f"{head} {names}".rstrip() + f" -> {counts()} (index v{seen})")
                if li.last_error:
                    log(f"error: {li.last_error}")
    th = threading.Thread(target=report, daemon=True)
    th.start()
    try:
        if a.serve_mcp:
            from .mcp_server import McpServer
            srv = McpServer(forge.root, live=True)
            srv._forges[os.path.realpath(forge.root)] = forge
            return srv.serve()
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        return 0
    finally:
        stop.set()
        forge.close()


def _cmd_bench(a: argparse.Namespace) -> int:
    from . import bench
    argv = [a.cases, "--budget", str(a.budget), "--file-match", a.file_match]
    for flag, val in (("--ablation", a.ablation), ("--validate", a.validate)):
        if val:
            argv.append(flag)
    for flag, val in (("--json", a.json), ("--md", a.md)):
        if val:
            argv += [flag, val]
    if not os.path.isfile(a.cases):
        raise CliError(f"cases file not found: {a.cases}")
    return bench.main(argv)


def _store(a: argparse.Namespace):
    from .trace import TraceStore
    if not os.path.isdir(a.root):
        raise CliError(_bad_path_msg(a.root))
    return TraceStore(a.root)


def _cmd_trace(a: argparse.Namespace) -> int:
    from . import trace as T
    act = a.trace_command
    if not act:
        raise CliError("a trace action is required (list, show, diff, why, prune)", 2)
    store = _store(a)
    try:
        if act == "list":
            rows = store.list_traces(limit=a.limit, since=a.since, source=a.source)
            if a.json:
                _write_stdout(json.dumps(rows, indent=1, ensure_ascii=False) + "\n")
                return 0
            if not rows:
                _write_stdout("no traces recorded (enable with CTXFORGE_TRACE=1 or `pack --trace`)\n")
                return 0
            lines = [f"{'ID':<28} {'SOURCE':<7} {'TOKENS':>13}  QUERY"]
            for r in rows:
                tok = f"{r.get('used_tokens')}/{r.get('budget')}"
                lines.append(f"{r['id']:<28} {r.get('source', ''):<7} {tok:>13}  {(r.get('query') or '-')[:60]}")
            _write_stdout("\n".join(lines) + "\n")
        elif act == "show":
            t = store.get_trace(a.id)
            if t is None:
                raise CliError(f"trace not found: {a.id}")
            _write_stdout((json.dumps(t, indent=1, ensure_ascii=False) if a.json else T.format_trace(t)) + "\n")
        elif act == "diff":
            d = store.diff_traces(a.a, a.b)
            _write_stdout((json.dumps(d, indent=1, ensure_ascii=False) if a.json else T.format_diff(d)) + "\n")
        elif act == "why":
            w = store.why_missing(a.id, a.key)
            _write_stdout((json.dumps(w, indent=1, ensure_ascii=False) if a.json else w["message"]) + "\n")
        else:
            removed = store.prune(a.max_days, a.max_mb)
            _write_stdout(f"removed {len(removed)} trace file(s)" + (": " + ", ".join(removed) if removed else "") + "\n")
    except KeyError as e:
        raise CliError(str(e.args[0]) if e.args else "trace not found")
    return 0


def _cmd_index(a: argparse.Namespace) -> int:
    from . import bundle as B
    act = a.index_command
    if not act:
        raise CliError("an index action is required (export, import, info)", 2)
    try:
        if act == "info":
            info = B.bundle_info(a.bundle)
            d = {"path": info.path, "format_version": info.format_version, "ctxforge_version": info.ctxforge_version,
                 "backend": info.backend, "created_at": info.created_at, "files": info.file_count,
                 "content_sha256": info.content_sha256, "size_bytes": info.size_bytes}
            if a.json:
                _write_stdout(json.dumps(d, indent=1) + "\n")
            else:
                _write_stdout("\n".join(f"{k + ':':<17}{v}" for k, v in d.items()) + "\n")
            return 0
        if not os.path.isdir(a.root):
            raise CliError(_bad_path_msg(a.root))
        if act == "export":
            info = B.export_bundle(a.root, a.out, a.backend)
            _write_stdout(f"exported {info.file_count} files to {a.out} ({info.size_bytes} bytes, "
                          f"sha256 {info.content_sha256[:12]})\n")
        else:
            st = B.import_bundle(a.root, a.bundle, verify=not a.no_verify)
            _write_stdout(f"imported {st.imported}/{st.total} files "
                          f"({st.skipped_changed} changed locally, {st.skipped_missing} missing locally; "
                          f"checksum {'verified' if st.verified else 'not verified'})\n")
    except B.BundleError as e:
        raise CliError(str(e))
    except OSError as e:
        raise CliError(f"{e.strerror or e}: {getattr(e, 'filename', '')}".strip())
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    for stream in (sys.stderr, sys.stdout):   # never crash on unencodable chars (cp1252/cp1254 consoles)
        try:
            stream.reconfigure(errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError, OSError):
            pass
    parser = _build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_usage(sys.stderr)
        sys.stderr.write("ctxforge: error: a command is required (pack, map, explain, stats, packages, watch, bench, trace, index, mcp)\n")
        return 2
    try:
        if args.command == "pack":
            return _cmd_pack(args)
        if args.command == "map":
            return _cmd_pack(args, map_mode=True)
        if args.command == "explain":
            return _cmd_explain(args)
        if args.command == "mcp":
            from .mcp_server import run as _run_mcp
            return _run_mcp(args.root, live=args.live)
        if args.command == "watch":
            return _cmd_watch(args)
        if args.command == "bench":
            return _cmd_bench(args)
        if args.command == "trace":
            return _cmd_trace(args)
        if args.command == "index":
            return _cmd_index(args)
        if args.command == "packages":
            return _cmd_packages(args)
        return _cmd_stats(args)
    except CliError as e:
        sys.stderr.write(f"ctxforge: error: {e}\n")
        return e.code
    except KeyboardInterrupt:
        sys.stderr.write("ctxforge: interrupted\n")
        return 130
    except BrokenPipeError:
        return 0
    except Exception as e:  # noqa: BLE001 - last-resort friendly message
        sys.stderr.write(f"ctxforge: error: {type(e).__name__}: {e}\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
