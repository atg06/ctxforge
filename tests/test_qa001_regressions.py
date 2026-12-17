"""QA-001 regression tests (one per defect found during independent QA)."""
import os
import subprocess
import sys

import pytest

from ctxforge.api import Forge
from ctxforge.models import SourceFile, split_lines
from ctxforge.rank import RankConfig, rank, tokenize


def _forge(root, **kw):
    return Forge(root, use_cache=kw.pop("use_cache", False), **kw)


def test_qa001_formfeed_and_u2028_must_not_shift_symbol_line_ranges(tmp_path):
    # str.splitlines() splits on \f and U+2028, which made every later symbol's
    # FULL body point at the wrong lines.
    src = 'X = 1\n\x0c\ndef alpha():\n    s = "a\u2028b"\n    return s\n\n\ndef beta():\n    return 2\n'
    (tmp_path / "m.py").write_bytes(src.encode("utf-8"))
    for be in ("regex", "treesitter"):
        out = _forge(str(tmp_path), backend=be).pack(query="beta", budget=2000)
        assert "def beta():\n    return 2" in out.text, be


def test_qa001_split_lines_only_splits_on_newlines():
    assert split_lines("a\x0cb\nc\r\nd\re\u2028f\n") == ["a\x0cb", "c", "d", "e\u2028f"]
    assert split_lines("") == []


def test_qa001_stem_derivational_expiration_matches_expires():
    assert tokenize("expiration")[0] == tokenize("expires")[0] == tokenize("expire")[0]
    assert tokenize("decoder")[0] == tokenize("decode")[0]
    assert tokenize("parser")[0] == tokenize("parse")[0]
    assert tokenize("header") != tokenize("head")


def test_qa001_query_matches_symbol_name_even_with_long_body_and_path_terms(tmp_path):
    filler = "\n".join(f"    value_{i} = compute(value_{i-1}) + 1" for i in range(1, 120))
    (tmp_path / "email").mkdir()
    (tmp_path / "email" / "feed.py").write_text(
        "def _parse_headers(self):\n" + filler + "\n    return value_119\n\n"
        "def other(self):\n    return headers_unrelated\n")
    (tmp_path / "email" / "misc.py").write_text(
        "def parse_things(x):\n    return x\n\ndef emailer(y):\n    return y\n")
    items = rank(_forge(str(tmp_path)).index(), query="parse email headers", config=RankConfig())
    keys = [i.key for i in items if "::" in i.key]
    assert keys.index("email/feed.py::_parse_headers") < keys.index("email/feed.py::other")
    assert keys[0] == "email/feed.py::_parse_headers"


def test_qa001_files_arg_with_dot_slash_prefix_keeps_hidden_dir_names(tmp_path):
    # old code used lstrip("./"), turning "./.hidden/a.py" into "hidden/a.py"
    (tmp_path / ".hidden").mkdir()
    (tmp_path / ".hidden" / "a.py").write_text("def f():\n    return 1\n")
    (tmp_path / "b.py").write_text("def g():\n    return 2\n")
    f = _forge(str(tmp_path))
    idx = f.index()
    if ".hidden/a.py" not in idx.files:
        pytest.skip("hidden dirs excluded by scanner")
    items = rank(idx, files=["./.hidden/a.py"])
    assert items[0].key.startswith(".hidden/a.py")


def test_qa001_cache_must_not_serve_stale_index_when_size_and_mtime_unchanged(tmp_path):
    p = tmp_path / "m.py"
    p.write_text("def aaaa():\n    return 1\n")
    st = os.stat(p)
    Forge(str(tmp_path)).index()
    p.write_text("def bbbb():\n    return 1\n")      # same size
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))  # same mtime
    idx = Forge(str(tmp_path)).index()
    names = {s.name for s in idx.iter_symbols()}
    assert names == {"bbbb"}


def test_qa001_bom_is_stripped_from_read_text(tmp_path):
    p = tmp_path / "a.py"
    p.write_bytes(b"\xef\xbb\xbfdef f():\r\n    return 1\r\n")
    sf = SourceFile(path="a.py", abs_path=str(p), language="python", size=1, mtime=0.0, sha1="x")
    assert not sf.read_text().startswith("\ufeff")
    assert sf.lines() == ["def f():", "    return 1"]


def test_qa001_files_entry_not_in_index_warns_on_stderr(tmp_path):
    (tmp_path / "a.py").write_text("def f():\n    return 1\n")
    r = subprocess.run([sys.executable, "-m", "ctxforge", "pack", str(tmp_path), "--no-cache",
                        "--files", "nope.py", "a.py", "-b", "500"],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0
    assert "nope.py" in r.stderr and "not in index" in r.stderr


@pytest.mark.parametrize("b", ["0", "-5"])
def test_qa001_nonpositive_budget_exits_2(tmp_path, b):
    (tmp_path / "a.py").write_text("def f():\n    return 1\n")
    r = subprocess.run([sys.executable, "-m", "ctxforge", "pack", str(tmp_path), "-q", "f", "-b", b],
                       capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 2


def test_qa001_diff_outside_git_repo_is_clean_error(tmp_path):
    (tmp_path / "a.py").write_text("def f():\n    return 1\n")
    env = dict(os.environ, GIT_CEILING_DIRECTORIES=str(tmp_path.parent))
    r = subprocess.run([sys.executable, "-m", "ctxforge", "pack", str(tmp_path), "--diff"],
                       capture_output=True, text=True, encoding="utf-8", env=env)
    assert r.returncode == 1 and "not a git repository" in r.stderr and "Traceback" not in r.stderr


def test_qa001_git_diff_non_ascii_filename_not_quoted(tmp_path):
    from ctxforge.rank import git_diff, parse_unified_diff
    def g(*a):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.email=a@b", "-c", "user.name=n", *a],
                       check=True, capture_output=True)
    g("init", "-q")
    f = tmp_path / "çay.py"
    f.write_text("def f():\n    return 1\n", encoding="utf-8")
    g("add", "-A"); g("commit", "-qm", "x")
    f.write_text("def f():\n    return 2\n", encoding="utf-8")
    assert "çay.py" in parse_unified_diff(git_diff(str(tmp_path)))


def test_qa001_non_utf8_and_binary_files_do_not_crash(tmp_path):
    (tmp_path / "l1.py").write_bytes(b'def caf():\n    return "\xe9"\n')
    (tmp_path / "junk.py").write_bytes(os.urandom(4000) + b"\x00")
    out = _forge(str(tmp_path)).pack(query="caf", budget=500)
    assert "caf" in out.text and out.tokens <= 500
