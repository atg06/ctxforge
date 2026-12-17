"""Repository scanner (OZ-001): dependency-free gitignore-aware file discovery."""
from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass
from typing import Optional

from .models import SourceFile

LANGUAGES = {
    ".py": "python", ".pyi": "python",
    ".js": "javascript", ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascript",
    ".ts": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".tsx": "tsx",
    ".go": "go", ".rs": "rust", ".java": "java",
    ".c": "c", ".h": "c",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".hh": "cpp",
    ".rb": "ruby",
    ".cs": "csharp", ".php": "php", ".kt": "kotlin", ".kts": "kotlin", ".swift": "swift",
    ".md": "markdown", ".markdown": "markdown",
    ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml",
}

DEFAULT_EXCLUDES = [
    ".git/", "node_modules/", "venv/", ".venv/", "__pycache__/", "dist/", "build/",
    ".hg/", ".svn/", ".ctxforge/",
    "*.min.js", "*.min.css", "*.map",
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Pipfile.lock",
    "Cargo.lock", "go.sum", "composer.lock", "Gemfile.lock", "uv.lock", "*.lock",
    "*.pyc", ".DS_Store",
]


_CPP_HINTS = re.compile(
    r"\bclass\s+\w+\s*(?:final\s*)?[{:;]|\bnamespace\s+\w+|\btemplate\s*<|\b(?:public|private|protected)\s*:(?!:)|"
    r"\bvirtual\b|\bconstexpr\b|\bnullptr\b|\boperator\s*[^\s\w]|\bstd::|\busing\s+namespace\b|\btypename\b|"
    r"\bnoexcept\b|\b(?:static|dynamic|reinterpret|const)_cast\s*<|\bextern\s+\"C\+\+\"|"
    r"#\s*include\s*<[a-z0-9_]+>|\bstruct\s+\w+\s*:\s*(?:public|private|protected)\b|\bthis->")
_C_COMMENTS = re.compile(r"//[^\n]*|/\*.*?\*/", re.S)


def detect_language(path: str, data: Optional[bytes] = None) -> str:
    """Language from the extension.  ``.h`` is C unless ``data`` (the file head) shows C++ constructs."""
    ext = os.path.splitext(path)[1].lower()
    lang = LANGUAGES.get(ext, "other")
    if ext == ".h" and data:
        try:
            head = _C_COMMENTS.sub(" ", data[:65536].decode("utf-8", "replace"))
        except Exception:
            return lang
        if _CPP_HINTS.search(head):
            return "cpp"
    return lang


# ---------------------------------------------------------------- glob matching

def _glob_to_regex(pat: str) -> str:
    """Translate a gitignore glob (no leading '/', no trailing '/') to a regex body."""
    i, n, out = 0, len(pat), []
    while i < n:
        c = pat[i]
        if c == "*":
            if pat.startswith("**", i):
                j = i
                while j < n and pat[j] == "*":
                    j += 1
                at_start = i == 0 or pat[i - 1] == "/"
                if at_start and j < n and pat[j] == "/":
                    out.append("(?:.*/)?")  # '**/' = zero or more dirs
                    i = j + 1
                    continue
                if at_start and j == n:
                    out.append(".*")  # trailing '**'
                    i = j
                    continue
                out.append("[^/]*")
                i = j
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = i + 1
            if j < n and pat[j] in "!^":
                j += 1
            if j < n and pat[j] == "]":
                j += 1
            while j < n and pat[j] != "]":
                j += 1
            if j >= n:
                out.append("\\[")
            else:
                body = pat[i + 1:j]
                if body and body[0] in "!^":
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = j
        elif c == "\\" and i + 1 < n:
            i += 1
            out.append(re.escape(pat[i]))
        else:
            out.append(re.escape(c))
        i += 1
    return "".join(out)


@dataclass
class _Rule:
    regex: "re.Pattern[str]"
    negate: bool
    dir_only: bool


def _parse_line(line: str) -> Optional[_Rule]:
    line = line.rstrip("\n").rstrip("\r")
    # trailing spaces are ignored unless escaped
    while line.endswith(" ") and not line.endswith("\\ "):
        line = line[:-1]
    if not line or line.startswith("#"):
        return None
    negate = False
    if line.startswith("!"):
        negate, line = True, line[1:]
    elif line.startswith("\\!") or line.startswith("\\#"):
        line = line[1:]
    if not line:
        return None
    dir_only = line.endswith("/")
    line = line.rstrip("/")
    if not line:
        return None
    anchored = "/" in line
    line = line.lstrip("/")
    body = _glob_to_regex(line)
    prefix = "^" if anchored else "^(?:.*/)?"
    return _Rule(re.compile(prefix + body + "$"), negate, dir_only)


class IgnoreMatcher:
    """gitignore-style rule list relative to some base directory."""

    def __init__(self, lines: list[str]):
        self.rules = [r for r in (_parse_line(l) for l in lines) if r]

    def decide(self, rel: str, is_dir: bool) -> Optional[bool]:
        """True = ignored, False = re-included, None = no rule matched. Last match wins."""
        result: Optional[bool] = None
        for r in self.rules:
            if r.dir_only and not is_dir:
                continue
            if r.regex.match(rel):
                result = not r.negate
        return result


def _read_lines(path: str) -> list[str]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read().splitlines()
    except OSError:
        return []


def _is_binary(data: bytes) -> bool:
    if not data:
        return False
    if b"\x00" in data:
        return True
    ctrl = sum(1 for b in data if b < 32 and b not in (9, 10, 13, 12, 27))
    if ctrl / len(data) > 0.30:
        return True
    try:
        data.decode("utf-8")
        return False
    except UnicodeDecodeError:
        # truncated multibyte tail is fine; otherwise require mostly ASCII
        high = sum(1 for b in data if b >= 128)
        return high / len(data) > 0.30


def _decide_stack(stack: list[tuple[str, IgnoreMatcher]], rel: str, is_dir: bool) -> bool:
    """Evaluate matchers root->deepest; the last decisive rule wins."""
    verdict = False
    for base, m in stack:
        sub = rel if not base else (rel[len(base) + 1:] if rel.startswith(base + "/") else None)
        if sub is None:
            continue
        d = m.decide(sub, is_dir)
        if d is not None:
            verdict = d
    return verdict


def scan(root: str, include: Optional[list[str]] = None,
         exclude: Optional[list[str]] = None,
         max_file_bytes: int = 512_000) -> list[SourceFile]:
    """Walk ``root`` and return text source files, sorted by posix path.

    Honors nested .gitignore and .ctxignore files, a built-in default exclude
    list, ``exclude`` (extra gitignore-style patterns), and ``include`` (if
    given, a file must match at least one include pattern). Skips binary files
    and files larger than ``max_file_bytes``. Symlinked directories are not followed.
    """
    root = os.path.abspath(root)
    base_stack: list[tuple[str, IgnoreMatcher]] = [("", IgnoreMatcher(DEFAULT_EXCLUDES))]
    if exclude:
        base_stack.append(("", IgnoreMatcher(list(exclude))))
    inc = IgnoreMatcher(list(include)) if include else None
    results: list[SourceFile] = []

    def walk(dir_abs: str, rel_dir: str, stack: list[tuple[str, IgnoreMatcher]]) -> None:
        local: list[str] = []
        for name in (".gitignore", ".ctxignore"):
            fp = os.path.join(dir_abs, name)
            if os.path.isfile(fp):
                local += _read_lines(fp)
        if local:
            # user exclude patterns keep top priority only at root; nested rules append after.
            stack = stack + [(rel_dir, IgnoreMatcher(local))]
        try:
            entries = sorted(os.scandir(dir_abs), key=lambda e: e.name)
        except OSError:
            return
        for e in entries:
            rel = f"{rel_dir}/{e.name}" if rel_dir else e.name
            try:
                is_dir = e.is_dir(follow_symlinks=False)
                is_file = e.is_file(follow_symlinks=False)
            except OSError:
                continue
            if not (is_dir or is_file):
                continue
            if _decide_stack(stack, rel, is_dir):
                continue
            if is_dir:
                walk(e.path, rel, stack)
                continue
            if inc is not None and not inc.decide(rel, False):
                continue
            try:
                st = e.stat()
                if st.st_size > max_file_bytes:
                    continue
                with open(e.path, "rb") as fh:
                    data = fh.read(max_file_bytes + 1)
            except OSError:
                continue
            if _is_binary(data[:8192]):
                continue
            results.append(SourceFile(
                path=rel, abs_path=e.path, language=detect_language(rel, data),
                size=st.st_size, mtime=st.st_mtime,
                sha1=hashlib.sha1(data).hexdigest(),
            ))

    walk(root, "", base_stack)
    results.sort(key=lambda f: f.path)
    return results
