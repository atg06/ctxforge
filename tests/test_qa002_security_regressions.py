"""QA-002 regressions: bundle path smuggling, git option injection, helpers."""
import gzip
import hashlib
import json
import os
import subprocess

import pytest

from ctxforge.api import Forge
from ctxforge.bundle import BundleError, export_bundle, import_bundle
from ctxforge.cli import main
from ctxforge.rank import GitError, git_diff


@pytest.fixture()
def repo(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("def handler(x):\n    return x\n\n\nclass K:\n    pass\n", encoding="utf-8")
    return tmp_path


def _canon(o):
    return json.dumps(o, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def test_bundle_rejects_foreign_symbol_paths(repo, tmp_path_factory):
    out = str(tmp_path_factory.mktemp("b") / "x.ctxbundle")
    export_bundle(str(repo), out)
    doc = json.load(gzip.open(out))
    for e in doc["index"].values():
        for s in e["fi"]["symbols"]:
            s["path"] = "../../etc/passwd"
    doc["manifest"]["content_sha256"] = hashlib.sha256(_canon(doc["index"])).hexdigest()
    evil = str(tmp_path_factory.mktemp("b") / "evil.ctxbundle")
    with gzip.open(evil, "wb") as fh:
        fh.write(_canon(doc))
    with pytest.raises(BundleError):
        import_bundle(str(repo), evil)
    # the cache must not serve the poisoned symbols
    out2 = Forge(str(repo)).pack(query="handler", budget=2000)
    assert "etc/passwd" not in out2.text


@pytest.mark.parametrize("rev", ["--output=PWNED", "-p", "--ext-diff"])
def test_git_rev_cannot_inject_options(repo, rev):
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    with pytest.raises(GitError, match="invalid git revision"):
        git_diff(str(repo), rev)
    assert not (repo / "PWNED").exists()


def test_mcp_git_rev_option_injection_is_an_error(repo):
    from ctxforge.mcp_server import McpServer
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    srv = McpServer(str(repo), live=False)
    try:
        res = srv.call_tool({"name": "pack_context",
                             "arguments": {"query": "x", "git_rev": f"--output={repo}/PWNED"}})
    finally:
        srv.close()
    assert res["isError"] is True
    assert not (repo / "PWNED").exists()


def test_windows_path_gets_hint(capsys):
    if os.name == "nt":
        pytest.skip("POSIX only")
    rc = main(["pack", "C:\\x", "-q", "a"])
    assert rc == 1
    assert "Windows-style" in capsys.readouterr().err


def test_unknown_package_message(repo, capsys):
    with pytest.raises(ValueError, match=r"\(none detected\)"):
        Forge(str(repo)).pack(query="a", budget=1000, package="nope")


def test_export_leaves_no_tmp_files(repo, tmp_path):
    out = tmp_path / "o" / "x.ctxbundle"
    export_bundle(str(repo), str(out))
    assert sorted(p.name for p in out.parent.iterdir()) == ["x.ctxbundle"]


def test_embed_tmp_names_are_unique_per_thread():
    import threading
    from ctxforge import embed
    names = set()
    t = threading.Thread(target=lambda: names.add(embed._tmp_name("/x/m.npz")))
    t.start(); t.join()
    names.add(embed._tmp_name("/x/m.npz"))
    assert len(names) == 2
