"""Watch mode (OZ-013): debounced change detection + an always-fresh index.

``Watcher`` reports batched :class:`ChangeSet` objects.  The default "poll"
backend is dependency-free (``os.scandir`` + mtime/size snapshots that honour
the scanner's ignore rules); the optional "watchdog" backend only provides
wake-ups, the actual change set is always computed by the same snapshot diff,
so both backends behave identically.

``LiveIndex`` keeps a ``RepoIndex`` current using ``cache.load_or_build``.
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import cache as _cache
from . import scanner as _sc
from .models import RepoIndex

ALWAYS_IGNORED = (".git", ".ctxforge")
_IGNORE_FILES = (".gitignore", ".ctxignore")
_BINARY_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".ico", ".bmp", ".webp", ".pdf", ".zip", ".gz",
    ".tar", ".7z", ".rar", ".exe", ".dll", ".so", ".dylib", ".class", ".jar", ".pyc",
    ".pyo", ".woff", ".woff2", ".ttf", ".otf", ".mp3", ".mp4", ".mov", ".sqlite", ".db",
}
_MAX_BYTES = 512_000
# A snapshot entry: (mtime_ns, size)
Snapshot = dict


@dataclass
class ChangeSet:
    added: list = field(default_factory=list)
    modified: list = field(default_factory=list)
    removed: list = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.added or self.modified or self.removed)

    @property
    def paths(self) -> list:
        return sorted(set(self.added) | set(self.modified) | set(self.removed))


def diff_snapshots(old: Snapshot, new: Snapshot) -> ChangeSet:
    return ChangeSet(
        added=sorted(p for p in new if p not in old),
        modified=sorted(p for p in new if p in old and new[p] != old[p]),
        removed=sorted(p for p in old if p not in new),
    )


def _watchdog_available() -> bool:
    try:
        import watchdog.observers  # noqa: F401
        return True
    except Exception:
        return False


class _Scanner:
    """Efficient snapshotter. Per directory it caches the ignore-evaluated child
    listing, keyed by the directory mtime and its ignore files' mtimes, so
    unchanged directories skip rule evaluation and file reads."""

    def __init__(self, root, include=None, exclude=None):
        self.root = os.path.abspath(root)
        self.base = [("", _sc.IgnoreMatcher(_sc.DEFAULT_EXCLUDES))]
        if exclude:
            self.base.append(("", _sc.IgnoreMatcher(list(exclude))))
        self.inc = _sc.IgnoreMatcher(list(include)) if include else None
        self._dirs: dict = {}  # rel_dir -> (key, subdirs[(name)], files[(name)], local_lines)

    @staticmethod
    def _mt(path):
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return None

    def snapshot(self) -> Snapshot:
        out: Snapshot = {}
        seen: set = set()
        self._walk(self.root, "", self.base, out, seen)
        for k in [k for k in self._dirs if k not in seen]:
            del self._dirs[k]
        return out

    def _walk(self, dir_abs, rel_dir, stack, out, seen):
        seen.add(rel_dir)
        key = (self._mt(dir_abs),) + tuple(
            self._mt(os.path.join(dir_abs, n)) for n in _IGNORE_FILES)
        cached = self._dirs.get(rel_dir)
        if cached is None or cached[0] != key:
            local = []
            for name in _IGNORE_FILES:
                fp = os.path.join(dir_abs, name)
                if os.path.isfile(fp):
                    local += _sc._read_lines(fp)
            matcher = _sc.IgnoreMatcher(local) if local else None
            local_stack = stack + [(rel_dir, matcher)] if matcher else stack
            subdirs, files = [], []
            try:
                it = list(os.scandir(dir_abs))
            except OSError:
                it = []
            for e in it:
                rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
                if e.name in ALWAYS_IGNORED:
                    continue
                try:
                    is_dir = e.is_dir(follow_symlinks=False)
                    is_file = e.is_file(follow_symlinks=False)
                except OSError:
                    continue
                if not (is_dir or is_file):
                    continue
                if _sc._decide_stack(local_stack, rel, is_dir):
                    continue
                if is_dir:
                    subdirs.append(e.name)
                else:
                    if os.path.splitext(e.name)[1].lower() in _BINARY_EXT:
                        continue
                    if self.inc is not None and not self.inc.decide(rel, False):
                        continue
                    files.append(e.name)
            cached = (key, subdirs, files, matcher)
            self._dirs[rel_dir] = cached
        _, subdirs, files, matcher = cached
        local_stack = stack + [(rel_dir, matcher)] if matcher else stack
        for name in files:
            rel = f"{rel_dir}/{name}" if rel_dir else name
            try:
                st = os.stat(os.path.join(dir_abs, name))
            except OSError:
                continue
            if st.st_size > _MAX_BYTES:
                continue
            out[rel] = (st.st_mtime_ns, st.st_size)
        for name in subdirs:
            rel = f"{rel_dir}/{name}" if rel_dir else name
            self._walk(os.path.join(dir_abs, name), rel, local_stack, out, seen)


class Watcher:
    """Thread-based debounced directory watcher."""

    def __init__(self, root, on_change: Callable[[ChangeSet], None], interval: float = 0.5,
                 debounce: float = 0.3, include=None, exclude=None, backend: str = "auto"):
        self.root = os.path.abspath(root)
        self.on_change = on_change
        self.interval = max(0.01, float(interval))
        self.debounce = max(0.0, float(debounce))
        self.requested_backend = backend
        self._scanner = _Scanner(self.root, include, exclude)
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._observer = None
        self.backend = "poll"
        self._baseline: Snapshot = {}

    # -- lifecycle
    def start(self) -> "Watcher":
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self._wake.clear()
        want = (self.requested_backend or "auto").lower()
        self.backend = "poll"
        if want in ("auto", "watchdog") and _watchdog_available():
            if self._start_watchdog():
                self.backend = "watchdog"
        self._baseline = self._scanner.snapshot()
        self._thread = threading.Thread(target=self._run, name="ctxforge-watch", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> bool:
        """Stop the watcher; returns True if the thread has ended."""
        self._stop.set()
        self._wake.set()
        obs, self._observer = self._observer, None
        if obs is not None:
            try:
                obs.stop()
                obs.join(timeout)
            except Exception:
                pass
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(timeout)
            alive = t.is_alive()
            if not alive:
                self._thread = None
            return not alive
        return True

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def __enter__(self) -> "Watcher":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    # -- watchdog wake-ups
    def _start_watchdog(self) -> bool:
        try:
            from watchdog.events import FileSystemEventHandler
            from watchdog.observers import Observer
        except Exception:
            return False
        outer = self

        class _H(FileSystemEventHandler):
            def on_any_event(self, event):
                for p in (getattr(event, "src_path", None), getattr(event, "dest_path", None)):
                    if p and outer._relevant(os.fsdecode(p)):
                        outer._wake.set()
                        return

        try:
            obs = Observer()
            obs.schedule(_H(), self.root, recursive=True)
            obs.daemon = True
            obs.start()
        except Exception:
            return False
        self._observer = obs
        return True

    def _relevant(self, path: str) -> bool:
        try:
            rel = os.path.relpath(path, self.root)
        except ValueError:
            return False
        parts = rel.replace("\\", "/").split("/")
        return not (parts[0] in ALWAYS_IGNORED or parts[0] == "..")

    # -- main loop
    def _run(self) -> None:
        last_seen = self._baseline
        last_change = 0.0
        # watchdog: only re-snapshot on wake-up (plus a slow safety poll)
        slow = max(self.interval, 5.0)
        while not self._stop.is_set():
            pending = last_seen != self._baseline
            if self.backend == "watchdog" and not pending:
                timeout = slow
            elif pending:
                timeout = min(self.interval, max(0.01, self.debounce / 2 or 0.01))
            else:
                timeout = self.interval
            woke = self._wake.wait(timeout)
            if self._stop.is_set():
                break
            self._wake.clear()
            try:
                cur = self._scanner.snapshot()
            except Exception:
                continue
            now = time.monotonic()
            if cur != last_seen:
                last_seen = cur
                last_change = now
            if last_seen != self._baseline and now - last_change >= self.debounce:
                cs = diff_snapshots(self._baseline, last_seen)
                self._baseline = last_seen
                if cs:
                    try:
                        self.on_change(cs)
                    except Exception:
                        pass
            elif woke and self.backend == "watchdog" and last_seen != self._baseline:
                self._wake.set()  # keep sampling until debounce elapses


class LiveIndex:
    """Continuously fresh ``RepoIndex``. Readers get the last complete index
    while a rebuild runs; swaps are atomic under a lock."""

    def __init__(self, root, backend: Optional[str] = None, interval: float = 0.5,
                 debounce: float = 0.3, include=None, exclude=None,
                 watch_backend: str = "auto", cache_path: Optional[str] = None):
        self.root = os.path.abspath(root)
        self.backend = backend
        self.include = include
        self.exclude = exclude
        self.cache_path = cache_path
        self._lock = threading.Condition()
        self._build_lock = threading.Lock()
        self._index: Optional[RepoIndex] = None
        self._version = 0
        self.last_error: Optional[BaseException] = None
        self.last_changes: Optional[ChangeSet] = None
        self._watcher = Watcher(self.root, self._on_change, interval=interval,
                                debounce=debounce, include=include, exclude=exclude,
                                backend=watch_backend)

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    @property
    def watcher(self) -> Watcher:
        return self._watcher

    def _rebuild(self) -> None:
        with self._build_lock:
            files = _sc.scan(self.root, include=self.include, exclude=self.exclude)
            idx, _ = _cache.load_or_build(self.root, files, self.backend,
                                          cache_path=self.cache_path)
            with self._lock:
                self._index = idx
                self._version += 1
                self._lock.notify_all()

    def _on_change(self, cs: ChangeSet) -> None:
        self.last_changes = cs
        try:
            self._rebuild()
            self.last_error = None
        except Exception as exc:  # keep serving the old snapshot
            self.last_error = exc

    def start(self) -> "LiveIndex":
        if not self._watcher.running:
            self._watcher.start()  # baseline first, so no change is lost during the build
        if self._index is None:
            self._rebuild()
        return self

    def stop(self, timeout: float = 5.0) -> bool:
        return self._watcher.stop(timeout)

    def get(self) -> RepoIndex:
        with self._lock:
            idx = self._index
        if idx is None:
            self._rebuild()
            with self._lock:
                idx = self._index
        return idx  # type: ignore[return-value]

    def wait_for_version(self, version: int, timeout: float = 10.0) -> bool:
        """Block until ``self.version >= version``; False on timeout."""
        deadline = time.monotonic() + timeout
        with self._lock:
            while self._version < version:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._lock.wait(left)
            return True

    def refresh(self) -> RepoIndex:
        self._rebuild()
        return self.get()

    def __enter__(self) -> "LiveIndex":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
