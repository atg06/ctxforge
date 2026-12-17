import os
import queue
import threading
import time

import pytest

from ctxforge import watch
from ctxforge.watch import ChangeSet, LiveIndex, Watcher

T = 8.0


def _w(root, q, backend="poll", **kw):
    kw.setdefault("interval", 0.05)
    kw.setdefault("debounce", 0.15)
    return Watcher(str(root), q.put, backend=backend, **kw)


def _bump(p):
    st = os.stat(p)
    os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))


def _collect(q, pred, timeout=T):
    end = time.monotonic() + timeout
    got = []
    while time.monotonic() < end:
        try:
            got.append(q.get(timeout=0.1))
        except queue.Empty:
            continue
        if pred(got):
            return got
    return got


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "a.py").write_text("def a():\n    return 1\n")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "b.py").write_text("def b():\n    pass\n")
    return tmp_path


def test_added(repo):
    q = queue.Queue()
    with _w(repo, q):
        (repo / "pkg" / "new.py").write_text("x = 1\n")
        got = _collect(q, lambda g: any("pkg/new.py" in c.added for c in g))
    assert any("pkg/new.py" in c.added for c in got)


def test_modified(repo):
    q = queue.Queue()
    with _w(repo, q):
        (repo / "a.py").write_text("def a():\n    return 22222\n")
        got = _collect(q, lambda g: any("a.py" in c.modified for c in g))
    assert any("a.py" in c.modified for c in got)


def test_removed(repo):
    q = queue.Queue()
    with _w(repo, q):
        os.remove(repo / "pkg" / "b.py")
        got = _collect(q, lambda g: any("pkg/b.py" in c.removed for c in g))
    assert any("pkg/b.py" in c.removed for c in got)


def test_debounce_batches_writes(repo):
    q = queue.Queue()
    with _w(repo, q, debounce=0.6):
        for i in range(5):
            (repo / f"f{i}.py").write_text(f"v{i} = {i}\n")
            time.sleep(0.05)
        got = _collect(q, lambda g: sum(len(c.added) for c in g) >= 5)
    assert len(got) == 1
    assert sorted(got[0].added) == [f"f{i}.py" for i in range(5)]


def test_gitignore_respected(repo):
    (repo / ".gitignore").write_text("secret/\n*.tmp\n")
    q = queue.Queue()
    with _w(repo, q):
        (repo / "secret").mkdir()
        (repo / "secret" / "k.py").write_text("x=1\n")
        (repo / "junk.tmp").write_text("x\n")
        (repo / "node_modules").mkdir()
        (repo / "node_modules" / "m.js").write_text("x\n")
        (repo / "real.py").write_text("y = 1\n")
        got = _collect(q, lambda g: any("real.py" in c.added for c in g))
    allp = {p for c in got for p in c.paths}
    assert "real.py" in allp
    assert not any(p.startswith(("secret", "node_modules")) or p.endswith(".tmp") for p in allp)


def test_exclude_and_include(repo):
    q = queue.Queue()
    with _w(repo, q, include=["*.py"], exclude=["pkg/"]):
        (repo / "pkg" / "c.py").write_text("x=1\n")
        (repo / "n.txt").write_text("x\n")
        (repo / "ok.py").write_text("x=1\n")
        got = _collect(q, lambda g: any("ok.py" in c.added for c in g))
    allp = {p for c in got for p in c.paths}
    assert allp == {"ok.py"}


def test_ctxforge_and_git_ignored(repo):
    q = queue.Queue()
    with _w(repo, q):
        (repo / ".ctxforge").mkdir()
        (repo / ".ctxforge" / "index.sqlite").write_text("x")
        (repo / ".git").mkdir()
        (repo / ".git" / "HEAD").write_text("ref")
        (repo / "sentinel.py").write_text("x=1\n")
        got = _collect(q, lambda g: any("sentinel.py" in c.added for c in g))
    allp = {p for c in got for p in c.paths}
    assert allp == {"sentinel.py"}


def test_gitignore_edit_takes_effect(repo):
    q = queue.Queue()
    with _w(repo, q):
        (repo / ".gitignore").write_text("late.py\n")
        _collect(q, lambda g: any(".gitignore" in c.added for c in g))
        (repo / "late.py").write_text("x=1\n")
        (repo / "after.py").write_text("x=1\n")
        got = _collect(q, lambda g: any("after.py" in c.added for c in g))
    assert not any("late.py" in c.added for c in got)


def test_stop_is_clean(repo):
    q = queue.Queue()
    before = threading.active_count()
    w = _w(repo, q).start()
    assert w.running
    t0 = time.monotonic()
    assert w.stop(timeout=3.0) is True
    assert time.monotonic() - t0 < 3.0
    assert not w.running
    assert not any(t.name == "ctxforge-watch" for t in threading.enumerate())
    assert threading.active_count() <= before
    (repo / "after_stop.py").write_text("x=1\n")
    time.sleep(0.3)
    assert q.empty()


def test_context_manager_restartable(repo):
    q = queue.Queue()
    w = _w(repo, q)
    with w:
        assert w.running
    assert not w.running
    with w:
        (repo / "z.py").write_text("x=1\n")
        got = _collect(q, lambda g: any("z.py" in c.added for c in g))
    assert got


def test_fallback_to_poll_without_watchdog(repo, monkeypatch):
    monkeypatch.setattr(watch, "_watchdog_available", lambda: False)
    q = queue.Queue()
    with _w(repo, q, backend="watchdog") as w:
        assert w.backend == "poll"
        (repo / "p.py").write_text("x=1\n")
        got = _collect(q, lambda g: any("p.py" in c.added for c in g))
    assert got


def test_watchdog_backend_if_installed(repo):
    if not watch._watchdog_available():
        pytest.skip("watchdog not installed")
    q = queue.Queue()
    with _w(repo, q, backend="watchdog") as w:
        assert w.backend == "watchdog"
        (repo / "wd.py").write_text("x=1\n")
        got = _collect(q, lambda g: any("wd.py" in c.added for c in g))
    assert got


def test_changeset_helpers():
    assert not ChangeSet()
    cs = ChangeSet(added=["b"], modified=["a"], removed=["c"])
    assert cs and cs.paths == ["a", "b", "c"]
    d = watch.diff_snapshots({"a": (1, 1), "b": (1, 1)}, {"b": (2, 1), "c": (1, 1)})
    assert (d.added, d.modified, d.removed) == (["c"], ["b"], ["a"])


def test_live_index_picks_up_new_symbol(repo):
    with LiveIndex(str(repo), interval=0.05, debounce=0.15) as li:
        idx = li.get()
        assert any(s.name == "a" for fi in idx.files.values() for s in fi.symbols)
        v = li.version
        assert v >= 1
        (repo / "a.py").write_text("def a():\n    return 1\n\ndef brand_new_symbol():\n    return 2\n")
        assert li.wait_for_version(v + 1, timeout=T)
        names = {s.name for fi in li.get().files.values() for s in fi.symbols}
        assert "brand_new_symbol" in names
        # old snapshot object untouched (consistent snapshots)
        assert "brand_new_symbol" not in {s.name for fi in idx.files.values() for s in fi.symbols}


def test_live_index_add_remove_and_no_ctxforge_loop(repo):
    with LiveIndex(str(repo), interval=0.05, debounce=0.15) as li:
        li.get()
        v = li.version
        (repo / "n.py").write_text("def nn():\n    pass\n")
        assert li.wait_for_version(v + 1, timeout=T)
        assert "n.py" in li.get().files
        v = li.version
        os.remove(repo / "n.py")
        assert li.wait_for_version(v + 1, timeout=T)
        assert "n.py" not in li.get().files
        # cache writes under .ctxforge must not trigger further rebuilds
        v = li.version
        time.sleep(0.5)
        assert li.version == v


def test_live_index_wait_timeout_and_stop(repo):
    li = LiveIndex(str(repo), interval=0.05, debounce=0.1)
    li.start()
    assert li.wait_for_version(10**6, timeout=0.2) is False
    assert li.stop() is True
    assert not any(t.name == "ctxforge-watch" for t in threading.enumerate())
