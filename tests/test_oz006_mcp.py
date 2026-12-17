"""OZ-006: MCP stdio server tests (real subprocess + handler unit tests)."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ctxforge import __version__
from ctxforge.mcp_server import TOOLS, McpServer

FIX = Path(__file__).parent / "fixtures"
PKG_ROOT = str(Path(__file__).parent.parent)


@pytest.fixture
def repo(tmp_path):
    dst = tmp_path / "rankrepo"
    shutil.copytree(FIX / "rankrepo", dst)
    return str(dst)


class Client:
    def __init__(self, root, entry=None):
        env = dict(os.environ)
        env["PYTHONPATH"] = PKG_ROOT + os.pathsep + env.get("PYTHONPATH", "")
        cmd = entry or [sys.executable, "-m", "ctxforge.mcp_server", "--root", root]
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=env, cwd=root)
        self._id = 0

    def send_raw(self, line: str):
        self.p.stdin.write(line.encode() + b"\n")
        self.p.stdin.flush()

    def recv(self):
        line = self.p.stdout.readline()
        assert line, self.p.stderr.read().decode()
        assert line.endswith(b"\n") and b"\n" not in line[:-1]
        return json.loads(line)

    def request(self, method, params=None):
        self._id += 1
        msg = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            msg["params"] = params
        self.send_raw(json.dumps(msg))
        r = self.recv()
        assert r["id"] == self._id
        return r

    def notify(self, method, params=None):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.send_raw(json.dumps(msg))

    def call(self, name, **args):
        return self.request("tools/call", {"name": name, "arguments": args})

    def handshake(self):
        r = self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "t", "version": "1"}})
        self.notify("notifications/initialized")
        return r

    def close(self):
        self.p.stdin.close()
        try:
            self.p.wait(timeout=10)
        finally:
            if self.p.poll() is None:
                self.p.kill()
            self.p.stdout.close()
            self.p.stderr.close()


@pytest.fixture
def client(repo):
    c = Client(repo)
    yield c
    c.close()


# ------------------------------------------------------------ end to end
def test_e2e_handshake_list_and_pack(client):
    r = client.handshake()
    res = r["result"]
    assert res["protocolVersion"] == "2025-06-18"
    assert "tools" in res["capabilities"]
    assert res["serverInfo"] == {"name": "ctxforge", "version": __version__}
    tools = client.request("tools/list")["result"]["tools"]
    assert {t["name"] for t in tools} == {"pack_context", "repo_map", "explain_selection", "index_stats",
                                            "find_symbol", "list_packages"}
    for t in tools:
        assert t["inputSchema"]["type"] == "object" and t["description"]
    out = client.call("pack_context", query="rank", budget=1500)["result"]
    assert out["isError"] is False
    assert out["content"][0]["type"] == "text" and out["content"][0]["text"].strip()
    sc = out["structuredContent"]
    assert sc["tokens"] <= 1500 and sc["budget"] == 1500 and sc["selected"] >= 1


def test_e2e_ping_and_sequential_calls(client):
    client.handshake()
    assert client.request("ping")["result"] == {}
    for i in range(3):
        r = client.call("pack_context", query="rank", budget=800 + 100 * i)["result"]
        assert r["isError"] is False
        assert r["structuredContent"]["tokens"] <= 800 + 100 * i
    assert client.call("index_stats")["result"]["structuredContent"]["files"] > 0
    assert client.request("ping")["result"] == {}


def test_e2e_unknown_method(client):
    client.handshake()
    r = client.request("does/not/exist")
    assert r["error"]["code"] == -32601


def test_e2e_malformed_json_then_recovers(client):
    client.handshake()
    client.send_raw("{not json")
    r = client.recv()
    assert r["error"]["code"] == -32700 and r["id"] is None
    assert client.request("ping")["result"] == {}


def test_e2e_path_outside_root_is_tool_error(client, tmp_path):
    client.handshake()
    outside = tmp_path / "other"
    outside.mkdir()
    r = client.call("pack_context", path=str(outside), query="x")
    assert "error" not in r
    assert r["result"]["isError"] is True
    r = client.call("repo_map", path="../")
    assert r["result"]["isError"] is True


def test_e2e_notification_gets_no_response(client):
    client.handshake()
    client.notify("notifications/cancelled", {"requestId": 99})
    client.notify("some/unknown/notification")
    # if a response had been emitted it would precede the ping reply
    r = client.request("ping")
    assert r["result"] == {} and r["id"] == client._id


def test_e2e_cli_entry_point(repo):
    c = Client(repo, entry=[sys.executable, "-m", "ctxforge.cli", "mcp", "--root", repo])
    try:
        assert c.handshake()["result"]["serverInfo"]["name"] == "ctxforge"
        assert c.request("tools/list")["result"]["tools"]
    finally:
        c.close()


def test_e2e_explain_and_map(client):
    client.handshake()
    r = client.call("explain_selection", query="rank", top=5, budget=1000)["result"]
    assert r["isError"] is False
    assert "| Rank |" in r["content"][0]["text"]
    assert 1 <= len(r["structuredContent"]["rows"]) <= 5
    m = client.call("repo_map", budget=600)["result"]
    assert m["isError"] is False and m["structuredContent"]["tokens"] <= 600


# ------------------------------------------------------------- unit tests
@pytest.fixture
def srv(repo):
    return McpServer(repo)


def req(method, params=None, rid=1):
    m = {"jsonrpc": "2.0", "id": rid, "method": method}
    if params is not None:
        m["params"] = params
    return m


def test_initialize_negotiation(srv):
    r = srv.handle(req("initialize", {"protocolVersion": "2024-11-05"}))
    assert r["result"]["protocolVersion"] == "2024-11-05"
    r = srv.handle(req("initialize", {"protocolVersion": "1999-01-01"}))
    assert r["result"]["protocolVersion"] == "2025-06-18"


def test_initialize_invalid_params(srv):
    assert srv.handle(req("initialize", {}))["error"]["code"] == -32602
    assert srv.handle(req("initialize", "x"))["error"]["code"] == -32602


def test_notifications_return_none(srv):
    assert srv.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert srv.initialized is True
    assert srv.handle({"jsonrpc": "2.0", "method": "nope"}) is None


def test_invalid_request_shapes(srv):
    assert srv.handle([1])["error"]["code"] == -32600
    assert srv.handle({"id": 1, "method": "ping"})["error"]["code"] == -32600
    assert srv.handle({"jsonrpc": "2.0", "id": 1})["error"]["code"] == -32600


def test_tools_call_invalid_params(srv):
    assert srv.handle(req("tools/call", {"name": "nope"}))["error"]["code"] == -32602
    assert srv.handle(req("tools/call", {}))["error"]["code"] == -32602
    assert srv.handle(req("tools/call", {"name": "index_stats", "arguments": []}))["error"]["code"] == -32602
    assert srv.handle(req("tools/call"))["error"]["code"] == -32602


def test_tool_argument_errors_are_iserror(srv):
    for args in ({"budget": -5}, {"budget": "9"}, {"format": "yaml"}, {"files": "a.py"}, {"query": 3}):
        r = srv.handle(req("tools/call", {"name": "pack_context", "arguments": args}))["result"]
        assert r["isError"] is True, args


def test_resolve_path_and_symlink_escape(srv, tmp_path):
    assert srv.resolve_path(None) == srv.root
    sub = Path(srv.root) / "sub"
    sub.mkdir()
    assert srv.resolve_path("sub") == os.path.realpath(sub)
    outside = tmp_path / "outside"
    outside.mkdir()
    link = Path(srv.root) / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    from ctxforge.mcp_server import ToolError
    with pytest.raises(ToolError):
        srv.resolve_path("link")


def test_forge_cached_per_root(srv):
    assert srv.forge(None) is srv.forge(".")


def test_handle_line_encoding(srv):
    assert srv.handle_line("   ") is None
    out = srv.handle_line(json.dumps(req("ping")))
    assert "\n" not in out and json.loads(out) == {"jsonrpc": "2.0", "id": 1, "result": {}}
    assert json.loads(srv.handle_line("[1,"))["error"]["code"] == -32700


def test_diff_text_and_git_error(srv):
    diff = ("--- a/x.py\n+++ b/x.py\n@@ -1,1 +1,1 @@\n-a\n+b\n")
    r = srv.handle(req("tools/call", {"name": "pack_context",
                                      "arguments": {"diff": diff, "budget": 1000}}))["result"]
    assert r["isError"] is False
    r = srv.handle(req("tools/call", {"name": "pack_context",
                                      "arguments": {"diff": "git", "budget": 1000}}))["result"]
    assert r["isError"] is True  # not a git repository -> tool error, not protocol error


def test_tools_schema_static():
    names = [t["name"] for t in TOOLS]
    assert names == ["pack_context", "repo_map", "explain_selection", "index_stats",
                     "find_symbol", "list_packages"]
    assert TOOLS[0]["inputSchema"]["properties"]["format"]["enum"]
