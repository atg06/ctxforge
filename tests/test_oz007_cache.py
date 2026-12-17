"""OZ-007: SQLite incremental index cache."""
import os
import shutil
import sqlite3
from pathlib import Path

import pytest

from ctxforge import cache as C
from ctxforge.parser import build_index, parse_file
from ctxforge.scanner import scan

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def repo(tmp_path):
    dst = tmp_path / "repo"
    shutil.copytree(FIX / "polyglot", dst)
    return str(dst)


def _bump(path: str, text: str):
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(text)
    st = os.stat(path)
    os.utime(path, (st.st_atime, st.st_mtime + 5))


def _snapshot(idx):
    return (
        sorted(idx.files),
        [(s.id, s.start_line, s.end_line, s.signature, s.parent) for s in idx.all_symbols()],
        {p: [(e.target, e.resolved_path) for e in fi.imports] for p, fi in idx.files.items()},
        {p: [(r.src_symbol, r.name, r.line, r.kind) for r in fi.references]
         for p, fi in idx.files.items()},
    )


def _py_files(files):
    return [f for f in files if f.language == "python"]


def test_first_run_all_miss_and_gitignore(repo):
    files = scan(repo)
    idx, st = C.load_or_build(repo, files)
    assert st.misses == len(files) and st.hits == 0 and st.removed == 0
    assert st.elapsed_ms >= 0
    d = Path(repo) / ".ctxforge"
    assert (d / "index.sqlite").exists()
    assert (d / ".gitignore").read_text().strip() == "*"


def test_second_run_all_hit(repo):
    files = scan(repo)
    C.load_or_build(repo, files)
    _, st = C.load_or_build(repo, scan(repo))
    assert st.hits == len(files) and st.misses == 0


def test_changed_file_only_that_misses(repo):
    files = scan(repo)
    C.load_or_build(repo, files)
    target = next(f for f in files if f.language == "python")
    _bump(target.abs_path, "\n\ndef zz_new_fn():\n    return 1\n")
    idx, st = C.load_or_build(repo, scan(repo))
    assert st.misses == 1 and st.hits == len(files) - 1
    assert any(s.name == "zz_new_fn" for s in idx.files[target.path].symbols)


def test_touch_only_is_hit_via_sha1(repo):
    files = scan(repo)
    C.load_or_build(repo, files)
    t = files[0]
    st0 = os.stat(t.abs_path)
    os.utime(t.abs_path, (st0.st_atime, st0.st_mtime + 100))
    _, st = C.load_or_build(repo, scan(repo))
    assert st.misses == 0 and st.hits == len(files)


def test_deleted_file_removed(repo):
    files = scan(repo)
    C.load_or_build(repo, files)
    victim = files[-1]
    os.remove(victim.abs_path)
    idx, st = C.load_or_build(repo, scan(repo))
    assert st.removed == 1 and victim.path not in idx.files
    con = sqlite3.connect(Path(repo) / ".ctxforge" / "index.sqlite")
    assert con.execute("SELECT COUNT(*) FROM files WHERE path=?", (victim.path,)).fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM payload WHERE path=?", (victim.path,)).fetchone()[0] == 0
    con.close()


def test_new_file_is_miss(repo):
    files = scan(repo)
    C.load_or_build(repo, files)
    Path(repo, "extra_mod.py").write_text("def extra():\n    return 2\n")
    idx, st = C.load_or_build(repo, scan(repo))
    assert st.misses == 1 and st.hits == len(files)
    assert "extra_mod.py" in idx.files


def test_roundtrip_serialization(repo):
    files = scan(repo)
    n = 0
    for sf in files:
        fi = parse_file(sf)
        fi.imports = fi.imports  # unresolved edges
        back = C.fileindex_from_dict(C.fileindex_to_dict(fi))
        assert back == fi
        n += len(fi.symbols)
    assert n > 0
    sf = files[0]
    assert C.sourcefile_from_dict(C.sourcefile_to_dict(sf)) == sf


def test_roundtrip_resolved_index(repo):
    files = scan(repo)
    idx = build_index(repo, files)
    for fi in idx.files.values():
        assert C.fileindex_from_dict(C.fileindex_to_dict(fi)) == fi
        for s in fi.symbols:
            assert C.symbol_from_dict(C.symbol_to_dict(s)) == s


def test_schema_version_change_rebuilds(repo, monkeypatch):
    files = scan(repo)
    C.load_or_build(repo, files)
    monkeypatch.setattr(C, "SCHEMA_VERSION", "999")
    _, st = C.load_or_build(repo, scan(repo))
    assert st.misses == len(files) and st.hits == 0 and st.rebuilt


def test_corrupt_db_recreated(repo):
    files = scan(repo)
    C.load_or_build(repo, files)
    db = Path(repo) / ".ctxforge" / "index.sqlite"
    db.write_bytes(b"this is definitely not an sqlite database" * 200)
    idx, st = C.load_or_build(repo, scan(repo))
    assert st.misses == len(files) and st.rebuilt
    _, st2 = C.load_or_build(repo, scan(repo))
    assert st2.hits == len(files)


def test_backend_change_invalidates(repo):
    files = scan(repo)
    _, st = C.load_or_build(repo, files, backend="regex")
    assert st.misses == len(files)
    _, st = C.load_or_build(repo, scan(repo), backend="regex")
    assert st.hits == len(files)
    if C._parser.treesitter_available():
        _, st = C.load_or_build(repo, scan(repo), backend="treesitter")
        assert st.misses == len(files) and st.hits == 0


def test_backend_change_via_meta(repo):
    files = scan(repo)
    C.load_or_build(repo, files, backend="regex")
    db = Path(repo) / ".ctxforge" / "index.sqlite"
    con = sqlite3.connect(db)
    con.execute("UPDATE meta SET value='other' WHERE key='backend'")
    con.commit()
    con.close()
    _, st = C.load_or_build(repo, scan(repo), backend="regex")
    assert st.misses == len(files)


@pytest.mark.parametrize("backend", ["regex", None])
def test_cached_equals_fresh_build(repo, backend):
    files = scan(repo)
    C.load_or_build(repo, files, backend=backend)           # populate
    idx, st = C.load_or_build(repo, scan(repo), backend=backend)  # all hits
    assert st.misses == 0
    assert _snapshot(idx) == _snapshot(build_index(repo, scan(repo), backend))


def test_incremental_resolution_matches_fresh(repo):
    """Adding/removing a module changes resolved_path of OTHER files' imports."""
    files = scan(repo)
    C.load_or_build(repo, files, backend="regex")
    py = _py_files(files)
    assert py
    stem = "zz_brand_new"
    Path(repo, stem + ".py").write_text("def thing():\n    pass\n")
    other = py[0]
    _bump(other.abs_path, f"\nimport {stem}\nfrom . import {stem} as _x\n")
    idx, st = C.load_or_build(repo, scan(repo), backend="regex")
    assert _snapshot(idx) == _snapshot(build_index(repo, scan(repo), "regex"))
    os.remove(os.path.join(repo, stem + ".py"))
    idx, st = C.load_or_build(repo, scan(repo), backend="regex")
    assert st.removed == 1
    assert _snapshot(idx) == _snapshot(build_index(repo, scan(repo), "regex"))


def test_hit_uses_current_sourcefile(repo):
    files = scan(repo)
    C.load_or_build(repo, files)
    files2 = scan(repo)
    idx, _ = C.load_or_build(repo, files2)
    for sf in files2:
        assert idx.files[sf.path].file is sf


def test_wal_and_concurrent_read(repo):
    files = scan(repo)
    C.load_or_build(repo, files)
    db = Path(repo) / ".ctxforge" / "index.sqlite"
    reader = sqlite3.connect(db)
    assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    reader.execute("BEGIN")
    reader.execute("SELECT COUNT(*) FROM files").fetchone()
    _bump(files[0].abs_path, "\n# changed\n")
    _, st = C.load_or_build(repo, scan(repo))   # writer works while reader is open
    assert st.misses == 1
    reader.rollback()
    reader.close()


def test_custom_cache_path_and_fixtures_untouched(repo, tmp_path):
    custom = tmp_path / "elsewhere" / "c.sqlite"
    files = scan(repo)
    C.load_or_build(repo, files, cache_path=str(custom))
    assert custom.exists()
    assert not (FIX / "polyglot" / ".ctxforge").exists()
    assert not (FIX / "minirepo" / ".ctxforge").exists()
