"""OZ-005: CLI tests (fixtures are copied to tmp_path)."""
import json
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from ctxforge import __version__
from ctxforge.cli import main
from ctxforge.tokens import get_tokenizer

FIX = Path(__file__).parent / "fixtures"
ROOT = Path(__file__).parent.parent


@pytest.fixture
def repo(tmp_path):
    dst = tmp_path / "rankrepo"
    shutil.copytree(FIX / "rankrepo", dst)
    return str(dst)


def run(capsys, *argv):
    code = main(list(argv))
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_no_command_is_usage_error(capsys):
    code, _, err = run(capsys)
    assert code == 2 and "command is required" in err


def test_pack_markdown_stdout_and_stderr_summary(capsys, repo):
    code, out, err = run(capsys, "pack", repo, "-q", "token budget", "-b", "3000", "--backend", "regex")
    assert code == 0
    assert "TokenBudget" in out and out.startswith("# ctxforge context")
    assert "/3000 tokens" in err and "selected of" in err and "cache:" in err and "full " in err


@pytest.mark.parametrize("budget", [200, 800, 3000, 20000])
def test_pack_output_within_budget_all_formats(capsys, repo, budget):
    tok = get_tokenizer("auto")
    for fmt in ("markdown", "xml", "json"):
        code, out, _ = run(capsys, "pack", repo, "-q", "lru cache eviction", "-b", str(budget), "-f", fmt)
        assert code == 0
        assert tok.count(out) <= budget


def test_pack_json_parses(capsys, repo):
    _, out, _ = run(capsys, "pack", repo, "-q", "http client", "-f", "json", "-b", "2000")
    doc = json.loads(out)
    assert doc["files"] and doc["budget"] == 2000


def test_pack_xml_parses(capsys, repo):
    _, out, _ = run(capsys, "pack", repo, "-q", "http client", "-f", "xml", "-b", "2000")
    assert ET.fromstring(out).tag == "context"


def test_pack_output_file(capsys, repo, tmp_path):
    dest = tmp_path / "out.md"
    code, out, err = run(capsys, "pack", repo, "-q", "auth", "-o", str(dest), "-b", "1500")
    assert code == 0 and out == "" and "tokens" in err
    assert dest.read_text(encoding="utf-8").startswith("# ctxforge")


def test_pack_files_option(capsys, repo):
    code, out, _ = run(capsys, "pack", repo, "--files", "mylib/util.py", "-b", "2000")
    assert code == 0 and "mylib/util.py" in out


def test_pack_diff_file(capsys, repo, tmp_path):
    diff = tmp_path / "x.diff"
    diff.write_text("--- a/mylib/db/queries.py\n+++ b/mylib/db/queries.py\n@@ -1,1 +1,1 @@\n-a\n+b\n")
    code, out, _ = run(capsys, "pack", repo, "--diff-file", str(diff), "-b", "2000")
    assert code == 0 and "mylib/db/queries.py" in out


def test_pack_diff_file_missing_is_runtime_error(capsys, repo):
    code, _, err = run(capsys, "pack", repo, "--diff-file", "/nonexistent.diff")
    assert code == 1 and "cannot read diff file" in err


def test_diff_and_diff_file_conflict(capsys, repo, tmp_path):
    d = tmp_path / "d.diff"
    d.write_text("")
    code, _, err = run(capsys, "pack", repo, "--diff", "--diff-file", str(d))
    assert code == 2


@pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")
def test_pack_git_diff(capsys, tmp_path):
    root = tmp_path / "g"
    shutil.copytree(FIX / "rankrepo", root)
    g = lambda *a: subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", *a],  # noqa: E731
                                  check=True, capture_output=True)
    g("init", "-q")
    g("add", "-A")
    g("commit", "-q", "-m", "i")
    p = root / "mylib" / "auth" / "users.py"
    p.write_text(p.read_text() + "\n\ndef freshly_added_fn():\n    return 1\n")
    code, out, _ = run(capsys, "pack", str(root), "--diff", "-b", "1500")
    assert code == 0 and "freshly_added_fn" in out
    code, out, _ = run(capsys, "pack", str(root), "--diff", "HEAD", "-b", "1500")
    assert code == 0 and "freshly_added_fn" in out


def test_git_diff_outside_repo_is_runtime_error(capsys, repo):
    code, _, err = run(capsys, "pack", repo, "--diff")
    assert code == 1 and "git" in err.lower()


def test_cache_hit_on_second_run(capsys, repo):
    _, _, e1 = run(capsys, "pack", repo, "-q", "cache", "-b", "1000")
    _, _, e2 = run(capsys, "pack", repo, "-q", "cache", "-b", "1000")
    assert "0 hit" in e1 and "0 miss" in e2 and "hit /" in e2
    assert (Path(repo) / ".ctxforge" / "index.sqlite").exists()


def test_no_cache_flag(capsys, repo):
    code, _, err = run(capsys, "pack", repo, "-q", "cache", "--no-cache", "-b", "1000")
    assert code == 0 and "cache: off" in err
    assert not (Path(repo) / ".ctxforge").exists()


def test_map_command(capsys, repo):
    code, out, err = run(capsys, "map", repo, "-b", "1200")
    assert code == 0 and out.startswith("# ctxforge repository map")
    assert "```python" in out and "/1200 tokens" in err
    assert "full 0" in err


def test_explain_table(capsys, repo):
    code, out, _ = run(capsys, "explain", repo, "-q", "token budget", "-b", "1500", "--top", "8")
    assert code == 0
    lines = out.splitlines()
    assert lines[0].split()[:4] == ["RANK", "SCORE", "RESOLUTION", "TOKENS"]
    assert "BM25 match" in out and "mylib/budget/budget.py" in out
    assert sum(1 for ln in lines if ln.split() and ln.split()[0].isdigit()) == 8


def test_stats_text_and_json(capsys, repo):
    code, out, _ = run(capsys, "stats", repo)
    assert code == 0 and "files:" in out and "python" in out and "most central symbols:" in out
    code, out, _ = run(capsys, "stats", repo, "--json")
    st = json.loads(out)
    assert st["files"] > 0 and len(st["most_central"]) == 10 and st["cache"]["used"] is True


def test_errors_usage_vs_runtime(capsys, repo, tmp_path):
    with pytest.raises(SystemExit) as e:
        main(["pack", repo, "-b", "0"])
    assert e.value.code == 2
    with pytest.raises(SystemExit) as e:
        main(["pack", repo, "-f", "yaml"])
    assert e.value.code == 2
    with pytest.raises(SystemExit) as e:
        main(["bogus"])
    assert e.value.code == 2
    capsys.readouterr()
    code, _, err = run(capsys, "pack", str(tmp_path / "nope"))
    assert code == 1 and "not found" in err
    code, _, err = run(capsys, "pack", repo, "--tokenizer", "nonsense")
    assert code == 2 and "unknown tokenizer" in err


def test_tiny_budget_warns(capsys, repo):
    code, out, err = run(capsys, "pack", repo, "-q", "x", "-b", "3")
    assert code == 0 and out == "" and "too small" in err


def test_python_dash_m_end_to_end():
    r = subprocess.run([sys.executable, "-m", "ctxforge", "pack", str(ROOT), "-q",
                        "token budget knapsack", "-b", "4000", "--no-cache"],
                       capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
    assert r.returncode == 0, r.stderr
    assert "ctxforge/packer.py" in r.stdout
    assert "tokens" in r.stderr
    v = subprocess.run([sys.executable, "-m", "ctxforge", "--version"], capture_output=True, text=True, cwd=str(ROOT))
    assert v.returncode == 0 and __version__ in v.stdout
