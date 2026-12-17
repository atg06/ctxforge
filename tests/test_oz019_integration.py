"""OZ-019: integration of the v0.2 modules into API, CLI and MCP (fixtures are copied to tmp_path)."""
import json
import os
import queue
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from ctxforge import __version__
from ctxforge.api import Forge
from ctxforge.cli import main
from ctxforge.trace import TraceStore

FIX = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).parent.parent
ENV = dict(os.environ, PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
ENV.pop("CTXFORGE_TRACE", None)


@pytest.fixture(autouse=True)
def _no_trace_env(monkeypatch):
    monkeypatch.delenv("CTXFORGE_TRACE", raising=False)
    monkeypatch.delenv("CTXFORGE_SOURCE", raising=False)


@pytest.fixture
def repo(tmp_path):
    dst = tmp_path / "rankrepo"
    shutil.copytree(FIX / "rankrepo", dst)
    return dst


@pytest.fixture
def mono(tmp_path):
    dst = tmp_path / "monorepo"
    shutil.copytree(FIX / "monorepo", dst)
    return dst


def run(capsys, *argv):
    code = main([str(a) for a in argv])
    cap = capsys.readouterr()
    return code, cap.out, cap.err


# ------------------------------------------------------------------ version
def test_version_is_020_everywhere(capsys):
    assert __version__ == "0.2.0"
    assert 'version = "0.2.0"' in (ROOT / "pyproject.toml").read_text()
    pj = json.loads((ROOT / "editors/vscode/package.json").read_text())
    assert pj["version"] == "0.2.0"
    with pytest.raises(SystemExit):
        main(["--version"])
    assert "0.2.0" in capsys.readouterr().out
    assert (ROOT / "editors/vscode/ctxforge-0.2.0.vsix").is_file()


def test_old_cache_is_invalidated_by_version(repo):
    Forge(str(repo)).index()
    db = repo / ".ctxforge" / "index.sqlite"
    assert db.is_file()
    con = sqlite3.connect(db)
    con.execute("UPDATE meta SET value='0.1.0' WHERE key='ctxforge_version'")
    con.commit()
    con.close()
    f = Forge(str(repo))
    f.index()
    assert f.info.cache_rebuilt is True and f.info.cache_misses > 0
    g = Forge(str(repo))
    g.index()
    assert g.info.cache_rebuilt is False and g.info.cache_misses == 0


def test_fixtures_stay_clean():
    for d in FIX.iterdir():
        assert not (d / ".ctxforge").exists(), d


# --------------------------------------------------------------------- API
@pytest.mark.parametrize("mode", ["auto", "off", "builtin", "external"])
def test_forge_semantic_modes_pack(repo, mode):
    out = Forge(str(repo), use_cache=False, semantic=mode).pack(query="rank symbols", budget=1500)
    assert out.tokens <= 1500 and out.result.items


def test_forge_semantic_validation(repo):
    with pytest.raises(ValueError):
        Forge(str(repo), semantic="turbo")
    with pytest.raises(ValueError):
        Forge(str(repo), live=True, use_cache=False)
    with pytest.raises(ValueError):
        Forge(str(repo), use_cache=False).pack(query="x", semantic="nope")


def test_forge_live_sees_new_symbol_and_closes(repo):
    with Forge(str(repo), live=True) as f:
        idx = f.index()
        assert "brand_new_widget" not in {s.name for s in idx.iter_symbols()}
        li = f.live_index
        v = li.version
        (repo / "fresh_module.py").write_text("def brand_new_widget(x):\n    return x * 2\n")
        assert li.wait_for_version(v + 1, timeout=15)
        assert "brand_new_widget" in {s.name for s in f.index().iter_symbols()}
        assert "fresh_module.py" in f.pack(query="brand new widget", budget=1000).text
        thr = li.watcher._thread
    assert f.live_index is None
    assert thr is None or not thr.is_alive()
    f.close()   # idempotent


def test_forge_live_sync_is_immediate(repo):
    with Forge(str(repo), live=True) as f:
        f.index()
        (repo / "sync_mod.py").write_text("def instantly_visible():\n    pass\n")
        assert f.sync() is True
        assert "instantly_visible" in {s.name for s in f.index().iter_symbols()}


def test_forge_trace_flag_and_env(repo, monkeypatch):
    f = Forge(str(repo), use_cache=False, trace=True)
    f.trace_source = "api"
    f.pack(query="rank", budget=1000)
    assert f.last_trace_id
    rec = TraceStore(str(repo)).get_trace(f.last_trace_id)
    assert rec["source"] == "api" and rec["query"] == "rank"
    assert "def " not in json.dumps(rec)             # keys + metadata only, no source text
    g = Forge(str(repo), use_cache=False)            # None -> env (unset -> off)
    g.pack(query="rank", budget=1000)
    assert g.last_trace_id is None
    monkeypatch.setenv("CTXFORGE_TRACE", "1")
    g.pack(query="rank", budget=1000)
    assert g.last_trace_id
    h = Forge(str(repo), use_cache=False, trace=False)
    h.pack(query="rank", budget=1000)
    assert h.last_trace_id is None
    f.pack(query="other thing", budget=1000, source="vscode")
    assert TraceStore(str(repo)).get_trace(f.last_trace_id)["source"] == "vscode"


def test_forge_packages_and_package_filter(mono):
    f = Forge(str(mono), use_cache=False)
    pm = f.packages()
    assert pm.is_monorepo and pm.get("@acme/ui") is not None
    assert f.packages() is pm                         # detected once per index snapshot
    out = f.pack(query="button", budget=3000, package="@acme/ui")
    paths = {c.path for c, _ in out.result.items}
    assert paths and all(p.startswith("packages/ui/") for p in paths)
    allp = {c.path for c, _ in f.pack(query="button", budget=3000).result.items}
    assert any(not p.startswith("packages/ui/") for p in allp)
    with pytest.raises(ValueError, match="unknown package"):
        f.pack(query="button", package="nope")
    assert f.rank("button", package="@acme/ui")


def test_forge_explain_structured(repo):
    f = Forge(str(repo), use_cache=False)
    rows = f.explain(query="rank", budget=600, top=0)
    d = f.explain(query="rank", budget=600, top=0, as_dict=True)
    assert d["mode"] == "explain" and d["ctxforge"] == __version__ and d["budget"] == 600
    assert len(d["rows"]) == len(rows)
    assert any(r["resolution"] is None for r in d["rows"])
    assert any(r["resolution"] in ("full", "signature", "name") for r in d["rows"])
    json.dumps(d)


def test_forge_stats_new_fields(mono):
    st = Forge(str(mono), use_cache=False).stats()
    assert st["version"] == __version__
    assert st["packages"]["count"] >= 8 and st["packages"]["monorepo"]
    assert 0.0 <= st["references"]["ratio"] <= 1.0 and st["references"]["total"] > 0
    assert st["semantic"]["active"] in ("builtin", "off") and st["semantic"]["builtin_backend"] in ("svd", "ri")


# --------------------------------------------------------------------- CLI
def test_cli_pack_map_semantic_and_package(capsys, mono):
    for sem in ("auto", "off", "builtin", "external"):
        code, out, err = run(capsys, "pack", mono, "-q", "button", "--semantic", sem, "--embed-model", "x/y", "-b", 1500)
        assert code == 0 and out.strip(), sem
    code, out, err = run(capsys, "pack", mono, "-q", "button", "--package", "@acme/ui", "-b", 2000, "-f", "json")
    assert code == 0
    assert {f["path"] for f in json.loads(out)["files"]} and all(
        f["path"].startswith("packages/ui/") for f in json.loads(out)["files"])
    code, out, _ = run(capsys, "map", mono, "--package", "@acme/ui", "-b", 800)
    assert code == 0 and "packages/ui" in out
    code, _, err = run(capsys, "pack", mono, "-q", "x", "--package", "nope")
    assert code == 2 and "unknown package" in err


def test_cli_explain_json_schema(capsys, repo):
    code, out, _ = run(capsys, "explain", repo, "-q", "rank", "-b", 600, "--top", 200, "-f", "json")
    assert code == 0
    d = json.loads(out)
    assert set(d) >= {"ctxforge", "mode", "query", "budget", "used_tokens", "rows"}
    assert d["mode"] == "explain" and d["query"] == "rank" and d["budget"] == 600
    keys = {"rank", "key", "path", "kind", "lines", "score", "resolution", "tokens", "reasons"}
    for r in d["rows"]:
        assert set(r) == keys
        assert r["resolution"] in (None, "full", "signature", "name")
        assert isinstance(r["reasons"], list)
        assert r["lines"] is None or (len(r["lines"]) == 2 and r["lines"][0] <= r["lines"][1])
        if r["resolution"] is None:
            assert r["tokens"] == 0
    assert [r["rank"] for r in d["rows"]] == list(range(1, len(d["rows"]) + 1))
    assert any(r["resolution"] is None for r in d["rows"])
    code, out, _ = run(capsys, "explain", repo, "-q", "rank", "--top", 3)       # text default unchanged
    assert code == 0 and out.startswith(" RANK") or "RANK" in out.splitlines()[0]


def test_cli_stats_shows_languages_packages_refs_embedding(capsys, mono):
    code, out, _ = run(capsys, "stats", mono)
    assert code == 0
    for needle in ("packages:", "references:", "embedding:", "languages:"):
        assert needle in out
    code, out, _ = run(capsys, "stats", mono, "--json")
    st = json.loads(out)
    assert st["packages"]["count"] >= 8 and "semantic" in st and "ratio" in st["references"]


def test_cli_stats_lists_new_languages(capsys):
    code, out, _ = run(capsys, "stats", FIX / "polyglot2", "--no-cache")
    assert code == 0
    langs = set(json.loads(run(capsys, "stats", FIX / "polyglot2", "--no-cache", "--json")[1])["languages"])
    assert langs & {"csharp", "php", "kotlin", "swift", "c", "cpp", "ruby"}


def test_cli_packages_text_and_json(capsys, mono):
    code, out, _ = run(capsys, "packages", mono)
    assert code == 0 and "@acme/ui" in out and "web -> @acme/api-client, @acme/ui" in out
    code, out, _ = run(capsys, "packages", mono, "--json")
    d = json.loads(out)
    assert d["monorepo"] is True
    names = {p["name"] for p in d["packages"]}
    assert {"@acme/ui", "@acme/api-client", "web", "acme_billing"} <= names
    assert d["graph"]["web"] == ["@acme/api-client", "@acme/ui"]
    ui = next(p for p in d["packages"] if p["name"] == "@acme/ui")
    assert "web" in ui["dependents"] and ui["files"] >= 1
    code, out, _ = run(capsys, "packages", FIX / "minirepo", "--no-cache")
    assert code == 0


def test_cli_trace_end_to_end(capsys, repo):
    code, out, _ = run(capsys, "trace", "--root", repo, "list")
    assert code == 0 and "no traces" in out
    code, _, err = run(capsys, "pack", repo, "-q", "rank symbols", "-b", 1200, "--trace")
    assert code == 0 and "trace:" in err
    tid1 = err.split("trace:")[1].split()[0]
    run(capsys, "pack", repo, "-q", "token budget", "-b", 800, "--trace")
    code, out, _ = run(capsys, "trace", "--root", repo, "list")
    assert code == 0 and tid1 in out and "token budget" in out and "cli" in out
    code, out, _ = run(capsys, "trace", "--root", repo, "list", "--json")
    rows = json.loads(out)
    assert len(rows) == 2 and rows[0]["source"] == "cli"
    id2 = rows[0]["id"]
    code, out, _ = run(capsys, "trace", "--root", repo, "show", tid1)
    assert code == 0 and "rank symbols" in out and "selected" in out
    code, out, _ = run(capsys, "trace", "--root", repo, "show", tid1, "--json")
    sel = json.loads(out)["items"][0]["key"]
    code, out, _ = run(capsys, "trace", "--root", repo, "diff", tid1, id2)
    assert code == 0 and "Trace diff" in out
    code, out, _ = run(capsys, "trace", "--root", repo, "why", tid1, sel)
    assert code == 0 and "selected" in out
    code, out, _ = run(capsys, "trace", "--root", repo, "why", tid1, "nope.py::ghost", "--json")
    assert json.loads(out)["status"] == "not_found"
    code, _, err = run(capsys, "trace", "--root", repo, "show", "zzz-unknown")
    assert code == 1 and "not found" in err
    code, out, _ = run(capsys, "trace", "--root", repo, "prune")
    assert code == 0 and "removed 0" in out


def test_cli_trace_off_by_default(capsys, repo):
    run(capsys, "pack", repo, "-q", "rank", "-b", 800)
    assert not (repo / ".ctxforge" / "traces").exists()


def test_cli_trace_requires_action(capsys, repo):
    code, _, err = run(capsys, "trace", "--root", repo)
    assert code == 2 and "action" in err


def test_cli_index_export_import_info(capsys, repo, tmp_path):
    bundle = tmp_path / "idx.ctxbundle"
    code, out, _ = run(capsys, "index", "--root", repo, "export", bundle)
    assert code == 0 and bundle.is_file() and "exported" in out
    code, out, _ = run(capsys, "index", "info", bundle)
    assert code == 0 and "0.2.0" in out and "content_sha256" in out
    code, out, _ = run(capsys, "index", "info", bundle, "--json")
    assert json.loads(out)["files"] >= 1
    clone = tmp_path / "clone"
    shutil.copytree(repo, clone, ignore=shutil.ignore_patterns(".ctxforge"))
    code, out, _ = run(capsys, "index", "--root", clone, "import", bundle)
    assert code == 0 and "checksum verified" in out
    f = Forge(str(clone))
    f.index()
    assert f.info.cache_misses == 0 and f.info.cache_hits >= 1
    bad = tmp_path / "bad.ctxbundle"
    bad.write_bytes(b"not a bundle")
    code, _, err = run(capsys, "index", "--root", clone, "import", bad)
    assert code == 1 and "ctxforge: error" in err
    code, _, err = run(capsys, "index", "info", tmp_path / "missing.ctxbundle")
    assert code == 1
    code, _, err = run(capsys, "index", "--root", clone)
    assert code == 2


def test_cli_bench_validate_and_run(capsys, repo, tmp_path):
    cases = tmp_path / "cases.jsonl"
    cases.write_text("\n".join(json.dumps(c) for c in [
        {"id": "a", "repo": str(repo), "query": "rank symbols", "gold": ["mylib/util.py"], "kind": "lexical"},
        {"id": "b", "repo": str(repo), "query": "pack budget", "gold": ["nope.py::ghost"], "kind": "semantic"},
    ]) + "\n")
    code, out, _ = run(capsys, "bench", cases, "--validate")
    assert code == 1 and "ghost" in out
    ok = tmp_path / "ok.jsonl"
    ok.write_text(cases.read_text().splitlines()[0] + "\n")
    code, out, _ = run(capsys, "bench", ok, "--validate")
    assert code == 0
    j, m = tmp_path / "r.json", tmp_path / "r.md"
    code, out, _ = run(capsys, "bench", ok, "--json", j, "--md", m)
    assert code == 0 and "Overall" in m.read_text() and json.loads(j.read_text())
    code, _, err = run(capsys, "bench", tmp_path / "none.jsonl")
    assert code == 1 and "not found" in err


def _stderr_reader(p):
    q: "queue.Queue[str]" = queue.Queue()

    def pump():
        for line in iter(p.stderr.readline, b""):
            q.put(line.decode("utf-8", "replace"))
    threading.Thread(target=pump, daemon=True).start()
    return q


def _wait_line(q, needle, timeout=20):
    end = time.time() + timeout
    seen = []
    while time.time() < end:
        try:
            line = q.get(timeout=0.2)
        except queue.Empty:
            continue
        seen.append(line)
        if needle in line:
            return line
    raise AssertionError(f"no {needle!r} in stderr: {seen}")


@pytest.mark.skipif(sys.platform == "win32", reason="SIGINT cannot be sent to a child process on Windows")
def test_cli_watch_reports_changes(repo):
    p = subprocess.Popen([sys.executable, "-m", "ctxforge", "watch", str(repo), "--interval", "0.05",
                          "--debounce", "0.1"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=ENV)
    try:
        q = _stderr_reader(p)
        assert "watching" in _wait_line(q, "watching")
        (repo / "added_by_test.py").write_text("def hello_watch():\n    return 1\n")
        line = _wait_line(q, "+1")
        assert "added_by_test.py" in line and "symbols" in line
    finally:
        p.send_signal(signal.SIGINT)
        try:
            assert p.wait(timeout=15) == 0
        finally:
            if p.poll() is None:
                p.kill()
            p.stdout.close()
            p.stderr.close()


# --------------------------------------------------------------------- MCP
class Client:
    def __init__(self, root, *flags, env=None):
        e = dict(ENV, **(env or {}))
        self.p = subprocess.Popen([sys.executable, "-m", "ctxforge", "mcp", "--root", str(root), *flags],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  env=e, cwd=str(root))
        self._id = 0

    def request(self, method, params=None):
        self._id += 1
        msg = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            msg["params"] = params
        self.p.stdin.write(json.dumps(msg).encode() + b"\n")
        self.p.stdin.flush()
        line = self.p.stdout.readline()
        assert line, self.p.stderr.read().decode()
        return json.loads(line)

    def call(self, tool, /, **args):
        return self.request("tools/call", {"name": tool, "arguments": args})["result"]

    def handshake(self):
        r = self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "t", "version": "1"}})
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode() + b"\n")
        self.p.stdin.flush()
        return r

    def close(self):
        self.p.stdin.close()
        try:
            self.p.wait(timeout=15)
        finally:
            if self.p.poll() is None:
                self.p.kill()
            self.p.stdout.close()
            self.p.stderr.close()


@pytest.fixture
def mcp_repo(repo):
    c = Client(repo)
    c.handshake()
    yield c, repo
    c.close()


def test_mcp_serverinfo_version_and_tools(mcp_repo):
    c, _ = mcp_repo
    r = c.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "t", "version": "1"}})
    assert r["result"]["serverInfo"]["version"] == "0.2.0"
    names = {t["name"] for t in c.request("tools/list")["result"]["tools"]}
    assert {"find_symbol", "list_packages"} <= names and "trace_recent" not in names


def test_mcp_find_symbol_by_name_and_query(mcp_repo):
    c, repo = mcp_repo
    sym = next(s for s in Forge(str(repo), use_cache=False).index().iter_symbols() if s.kind == "function")
    r = c.call("find_symbol", name=sym.name)
    assert r["isError"] is False
    res = r["structuredContent"]["results"]
    assert res[0]["name"] == sym.name and res[0]["match"] == "exact name"
    assert res[0]["path"] and len(res[0]["lines"]) == 2 and "signature" in res[0]
    r = c.call("find_symbol", query="sign in a user and verify the password", limit=5)
    got = r["structuredContent"]["results"]
    assert r["isError"] is False and 1 <= len(got) <= 5
    assert any(x["name"] in ("login", "hash_password", "SessionManager") for x in got)
    r = c.call("find_symbol", name=sym.name[:4], kind="class")
    assert all(x["kind"] == "class" for x in r["structuredContent"]["results"])
    assert c.call("find_symbol")["isError"] is True
    assert c.call("find_symbol", name="x", package="nope")["isError"] is True
    assert c.call("find_symbol", query="x", semantic="bogus")["isError"] is True


def test_mcp_list_packages_and_package_filter(mono):
    c = Client(mono)
    try:
        c.handshake()
        r = c.call("list_packages")
        pk = {p["name"]: p for p in r["structuredContent"]["packages"]}
        assert r["structuredContent"]["monorepo"] and "@acme/ui" in pk
        assert pk["web"]["deps"] == ["@acme/api-client", "@acme/ui"]
        r = c.call("pack_context", query="button", budget=2000, package="@acme/ui", semantic="off")
        assert r["isError"] is False and "packages/ui" in r["content"][0]["text"]
        assert "apps/web" not in r["content"][0]["text"]
        assert c.call("pack_context", query="x", package="nope")["isError"] is True
        r = c.call("find_symbol", name="Button", package="@acme/ui")
        assert all(x["path"].startswith("packages/ui/") for x in r["structuredContent"]["results"])
        r = c.call("explain_selection", query="button", package="@acme/ui", semantic="builtin")
        assert r["structuredContent"]["rows"]
        assert c.call("repo_map", budget=500, package="@acme/ui")["isError"] is False
    finally:
        c.close()


def test_mcp_trace_recent_and_source(repo):
    c = Client(repo, env={"CTXFORGE_TRACE": "1"})
    try:
        c.handshake()
        assert "trace_recent" in {t["name"] for t in c.request("tools/list")["result"]["tools"]}
        assert c.call("trace_recent")["structuredContent"]["traces"] == []
        r = c.call("pack_context", query="rank symbols", budget=1000)
        tid = r["structuredContent"]["trace_id"]
        r = c.call("trace_recent", limit=5)
        assert r["isError"] is False and r["structuredContent"]["traces"][0]["id"] == tid
        assert r["structuredContent"]["traces"][0]["source"] == "mcp"
        r = c.call("trace_recent", id=tid[:20])
        assert r["structuredContent"]["trace"]["query"] == "rank symbols"
        assert c.call("trace_recent", id="nope")["isError"] is True
    finally:
        c.close()
    assert TraceStore(str(repo)).get_trace(tid)["source"] == "mcp"


def test_mcp_trace_tool_errors_when_disabled(mcp_repo):
    c, _ = mcp_repo
    r = c.call("trace_recent")
    assert r["isError"] is True and "disabled" in r["content"][0]["text"]
    r = c.call("pack_context", query="rank", budget=800)
    assert "trace_id" not in r["structuredContent"]


@pytest.mark.parametrize("flags", [(), ("--no-live",)])
def test_mcp_sees_edits_live_and_no_live(repo, flags):
    c = Client(repo, *flags)
    try:
        c.handshake()
        before = c.call("find_symbol", name="zebra_crossing_handler")["structuredContent"]["results"]
        assert all(x["path"] != "zebra.py" for x in before)
        (repo / "zebra.py").write_text("def zebra_crossing_handler(a):\n    return a\n")
        r = c.call("find_symbol", name="zebra_crossing_handler")
        assert r["structuredContent"]["results"][0]["path"] == "zebra.py"
    finally:
        c.close()
