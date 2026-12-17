"""Monorepo package detection (OZ-017).

``detect_packages(root, files)`` finds package manifests (package.json,
pyproject.toml, setup.py/cfg, go.mod, Cargo.toml, pom.xml, build.gradle(.kts),
*.csproj, composer.json, Gemfile/*.gemspec, Package.swift), assigns every file
to its nearest enclosing package directory and builds a package dependency
graph from internal (workspace / path / replace) dependencies. Pure stdlib.
"""
from __future__ import annotations

import json
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

try:  # py3.11+
    import tomllib as _toml
except Exception:  # pragma: no cover
    _toml = None


@dataclass
class Package:
    name: str
    root_dir: str          # repo-relative posix dir ("" = repo root)
    manifest: str          # repo-relative manifest path
    kind: str              # npm|python|go|cargo|maven|gradle|dotnet|composer|ruby|swift
    deps: list[str] = field(default_factory=list)   # names of internal packages
    base: str = ""         # manifest name; ``name`` gets an ``@kind`` / ``@dir`` suffix when it is shared

    def contains(self, path: str) -> bool:
        return self.root_dir == "" or path == self.root_dir or path.startswith(self.root_dir + "/")


class AmbiguousPackage(ValueError):
    """A package name matches several packages (same name in e.g. npm and python)."""


class PackageMap:
    def __init__(self, packages: Optional[list[Package]] = None) -> None:
        self.packages: list[Package] = list(packages or [])
        self._by_dir = {p.root_dir: p for p in self.packages}
        self._by_name: dict[str, Package] = {}
        for p in self.packages:
            self._by_name.setdefault(p.name, p)

    def __len__(self) -> int:
        return len(self.packages)

    def __bool__(self) -> bool:
        return bool(self.packages)

    @property
    def is_monorepo(self) -> bool:
        return len(self.packages) > 1

    def get(self, name: str) -> Optional[Package]:
        return self._by_name.get(name)

    def package_of(self, path: str) -> Optional[Package]:
        """Nearest enclosing package of a repo-relative path (symbol ids allowed)."""
        path = path.split("::", 1)[0].replace("\\", "/")
        d = posixpath.dirname(path)
        while True:
            p = self._by_dir.get(d)
            if p is not None:
                return p
            if d in ("", "."):
                return None
            d = posixpath.dirname(d)

    def deps_of(self, name: str) -> list[str]:
        p = self._by_name.get(name)
        return list(p.deps) if p else []

    def dependents_of(self, name: str) -> list[str]:
        return sorted(p.name for p in self.packages if name in p.deps)

    def graph(self) -> dict[str, list[str]]:
        return {p.name: list(p.deps) for p in self.packages}

    def resolve_name(self, ident: str) -> Optional[Package]:
        """Find a package by name, root directory ('packages/ui') or ``name@kind``.
        Raises :class:`AmbiguousPackage` when a bare name matches several packages."""
        p = self._by_name.get(ident)
        if p is not None:
            return p
        p = self._by_dir.get(ident.strip("/").replace("\\", "/"))
        if p is not None:
            return p
        base, sep, kind = ident.rpartition("@")
        if sep and base:
            hits = [q for q in self.packages if (q.base or q.name) == base and q.kind == kind]
            if len(hits) == 1:
                return hits[0]
            if len(hits) > 1:
                raise AmbiguousPackage(self._ambiguous_msg(ident, hits))
        hits = [q for q in self.packages if q.base == ident]
        if len(hits) == 1:
            return hits[0]
        if hits:
            raise AmbiguousPackage(self._ambiguous_msg(ident, hits))
        return None

    @staticmethod
    def _ambiguous_msg(ident: str, hits: list) -> str:
        opts = ", ".join(f"{h.name} ({h.kind}, dir '{h.root_dir or '.'}')" for h in hits)
        return f"package name {ident!r} is ambiguous: {opts}; use name@kind or the package directory"


# ------------------------------------------------------------------ helpers
def _norm_py(n: str) -> str:
    return re.sub(r"[-_.]+", "-", n).lower()


def _join(d: str, rel: str) -> str:
    rel = rel.replace("\\", "/")
    out = posixpath.normpath(posixpath.join(d, rel))
    return "" if out == "." else out


def _read(root: str, rel: str) -> str:
    try:
        return (Path(root) / rel).read_bytes().decode("utf-8-sig", errors="replace")
    except OSError:
        return ""


def _toml_load(text: str) -> dict:
    if _toml is None or not text:
        return {}
    try:
        return _toml.loads(text)
    except Exception:
        return {}


def _json_load(text: str) -> dict:
    try:
        v = json.loads(text)
        return v if isinstance(v, dict) else {}
    except Exception:
        return {}


# Raw package: deps are (kind, value) -> "name" | "path"
@dataclass
class _Raw:
    name: str
    dir: str
    manifest: str
    kind: str
    names: list[str] = field(default_factory=list)
    paths: list[str] = field(default_factory=list)   # repo-relative dirs


# ----------------------------------------------------------------- parsers
def _p_npm(root, rel, d) -> Optional[_Raw]:
    j = _json_load(_read(root, rel))
    name = j.get("name")
    if not isinstance(name, str) or not name:
        return None  # workspace root without a name is not a package
    r = _Raw(name, d, rel, "npm")
    for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        deps = j.get(key)
        if isinstance(deps, dict):
            for dn, spec in deps.items():
                r.names.append(dn)
                if isinstance(spec, str) and spec.startswith(("file:", "link:")):
                    r.paths.append(_join(d, spec.split(":", 1)[1]))
    return r


def _pep508_name(s: str) -> str:
    m = re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", s)
    return _norm_py(m.group(1)) if m else ""


def _p_pyproject(root, rel, d) -> Optional[_Raw]:
    t = _toml_load(_read(root, rel))
    proj = t.get("project") if isinstance(t.get("project"), dict) else {}
    poetry = (t.get("tool") or {}).get("poetry") if isinstance(t.get("tool"), dict) else None
    poetry = poetry if isinstance(poetry, dict) else {}
    name = proj.get("name") or poetry.get("name")
    if not isinstance(name, str) or not name:
        return None
    r = _Raw(name, d, rel, "python")
    for key in ("dependencies",):
        for s in proj.get(key) or []:
            if isinstance(s, str):
                r.names.append(_pep508_name(s))
    for grp in (proj.get("optional-dependencies") or {}).values():
        for s in grp or []:
            if isinstance(s, str):
                r.names.append(_pep508_name(s))
    for sect in ("dependencies", "dev-dependencies"):
        for dn, spec in (poetry.get(sect) or {}).items():
            r.names.append(_norm_py(dn))
            if isinstance(spec, dict) and isinstance(spec.get("path"), str):
                r.paths.append(_join(d, spec["path"]))
    uv = ((t.get("tool") or {}).get("uv") or {}) if isinstance(t.get("tool"), dict) else {}
    for dn, spec in (uv.get("sources") or {}).items():
        if isinstance(spec, dict) and (spec.get("workspace") or spec.get("path")):
            r.names.append(_norm_py(dn))
            if isinstance(spec.get("path"), str):
                r.paths.append(_join(d, spec["path"]))
    return r


def _p_setup(root, rel, d) -> Optional[_Raw]:
    text = _read(root, rel)
    name = None
    if rel.endswith("setup.cfg"):
        m = re.search(r"^\s*name\s*=\s*(\S+)", text, re.M)
        name = m.group(1) if m else None
    else:
        m = re.search(r"\bname\s*=\s*['\"]([^'\"]+)['\"]", text)
        name = m.group(1) if m else None
    if not name:
        return None
    r = _Raw(name, d, rel, "python")
    for m in re.finditer(r"['\"]([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:[<>=!~;\[ ][^'\"]*)?['\"]", text):
        r.names.append(_norm_py(m.group(1)))
    return r


def _p_gomod(root, rel, d) -> Optional[_Raw]:
    text = _read(root, rel)
    m = re.search(r"^\s*module\s+(\S+)", text, re.M)
    if not m:
        return None
    r = _Raw(m.group(1).strip('"'), d, rel, "go")
    in_block = None
    for line in text.splitlines():
        line = line.split("//", 1)[0].strip()
        if not line:
            continue
        if in_block:
            if line == ")":
                in_block = None
                continue
            body = line
            kw = in_block
        else:
            mm = re.match(r"(require|replace)\s*(\()?\s*(.*)$", line)
            if not mm:
                continue
            kw = mm.group(1)
            if mm.group(2):
                in_block = kw
                continue
            body = mm.group(3)
        if kw == "require":
            parts = body.split()
            if parts:
                r.names.append(parts[0])
        elif kw == "replace" and "=>" in body:
            lhs, rhs = body.split("=>", 1)
            lhs_n, rhs_p = lhs.split()[0], rhs.split()[0]
            if rhs_p.startswith(("./", "../", ".")):
                r.names.append(lhs_n)
                r.paths.append(_join(d, rhs_p))
    return r


def _p_cargo(root, rel, d) -> Optional[_Raw]:
    t = _toml_load(_read(root, rel))
    pk = t.get("package")
    if not isinstance(pk, dict) or not isinstance(pk.get("name"), str):
        return None
    r = _Raw(pk["name"], d, rel, "cargo")
    tables = [t]
    for tgt in (t.get("target") or {}).values():
        if isinstance(tgt, dict):
            tables.append(tgt)
    for tb in tables:
        for sect in ("dependencies", "dev-dependencies", "build-dependencies"):
            for dn, spec in (tb.get(sect) or {}).items():
                if isinstance(spec, dict):
                    if isinstance(spec.get("path"), str):
                        r.paths.append(_join(d, spec["path"]))
                    r.names.append(spec.get("package") or dn)
                    if spec.get("workspace"):
                        r.names.append(dn)
                else:
                    r.names.append(dn)
    return r


def _strip_ns(xml: str) -> str:
    return re.sub(r"<(/?)\w+:", r"<\1", re.sub(r"\sxmlns(:\w+)?=(\"[^\"]*\"|'[^']*')", "", xml))


def _p_pom(root, rel, d) -> Optional[_Raw]:
    import xml.etree.ElementTree as ET
    try:
        el = ET.fromstring(_strip_ns(_read(root, rel)))
    except Exception:
        return None
    aid = el.find("artifactId")
    if aid is None or not (aid.text or "").strip():
        return None
    r = _Raw(aid.text.strip(), d, rel, "maven")
    for dep in el.iter("dependency"):
        a = dep.find("artifactId")
        if a is not None and a.text:
            r.names.append(a.text.strip())
    return r


def _p_gradle(root, rel, d) -> Optional[_Raw]:
    text = _read(root, rel)
    base = posixpath.basename(rel)
    name = None
    if base.startswith("settings.gradle"):
        m = re.search(r"rootProject\.name\s*=\s*['\"]([^'\"]+)['\"]", text)
        name = m.group(1) if m else None
    else:
        sd = _find_settings(root, d)
        if sd is not None and sd == d:
            name = None
    r_name = name or (posixpath.basename(d) or Path(root).resolve().name)
    r = _Raw(r_name, d, rel, "gradle")
    # project(':a:b') -> dir relative to the settings (root) dir
    base_dir = _find_settings(root, d)
    base_dir = "" if base_dir is None else base_dir
    for m in re.finditer(r"project\(\s*['\"]:?([^'\"]+)['\"]\s*\)", text):
        r.paths.append(_join(base_dir, m.group(1).replace(":", "/")))
    return r


def _find_settings(root: str, d: str) -> Optional[str]:
    cur = d
    while True:
        for n in ("settings.gradle", "settings.gradle.kts"):
            if (Path(root) / cur / n).is_file():
                return cur
        if cur == "":
            return None
        cur = posixpath.dirname(cur)


def _p_csproj(root, rel, d) -> Optional[_Raw]:
    text = _read(root, rel)
    name = posixpath.basename(rel).rsplit(".", 1)[0]
    for tag in ("PackageId", "AssemblyName"):
        m = re.search(rf"<{tag}>\s*([^<\s]+)\s*</{tag}>", text)
        if m and "$(" not in m.group(1):
            name = m.group(1)
            break
    r = _Raw(name, d, rel, "dotnet")
    for m in re.finditer(r"<ProjectReference\s+[^>]*Include=\"([^\"]+)\"", text):
        ref = m.group(1).replace("\\", "/")
        r.paths.append(_join(d, posixpath.dirname(ref)))
        r.names.append(posixpath.basename(ref).rsplit(".", 1)[0])
    return r


def _p_composer(root, rel, d) -> Optional[_Raw]:
    j = _json_load(_read(root, rel))
    name = j.get("name")
    if not isinstance(name, str) or not name:
        return None
    r = _Raw(name, d, rel, "composer")
    for key in ("require", "require-dev"):
        if isinstance(j.get(key), dict):
            r.names.extend(j[key].keys())
    for repo in j.get("repositories") or []:
        if isinstance(repo, dict) and repo.get("type") == "path" and isinstance(repo.get("url"), str):
            r.paths.append(_join(d, repo["url"]))
    return r


def _p_ruby(root, rel, d) -> Optional[_Raw]:
    text = _read(root, rel)
    base = posixpath.basename(rel)
    if base.endswith(".gemspec"):
        m = re.search(r"\.name\s*=\s*['\"]([^'\"]+)['\"]", text)
        name = m.group(1) if m else base[:-8]
    else:
        name = posixpath.basename(d) or Path(root).resolve().name
    r = _Raw(name, d, rel, "ruby")
    for m in re.finditer(r"^\s*(?:gem|add(?:_runtime|_development)?_dependency)\s*\(?\s*['\"]([^'\"]+)['\"]([^\n]*)", text, re.M):
        r.names.append(m.group(1))
        pm = re.search(r"path:\s*['\"]([^'\"]+)['\"]", m.group(2))
        if pm:
            r.paths.append(_join(d, pm.group(1)))
    return r


def _p_swift(root, rel, d) -> Optional[_Raw]:
    text = _read(root, rel)
    m = re.search(r"Package\s*\(\s*name:\s*\"([^\"]+)\"", text)
    r = _Raw(m.group(1) if m else (posixpath.basename(d) or "package"), d, rel, "swift")
    for pm in re.finditer(r"\.package\s*\(\s*(?:name:\s*\"[^\"]*\"\s*,\s*)?path:\s*\"([^\"]+)\"", text):
        r.paths.append(_join(d, pm.group(1)))
    return r


# manifest basename (or suffix) -> (priority, parser)
_EXACT = {
    "package.json": (0, _p_npm),
    "pyproject.toml": (1, _p_pyproject),
    "go.mod": (2, _p_gomod),
    "Cargo.toml": (3, _p_cargo),
    "pom.xml": (4, _p_pom),
    "build.gradle": (5, _p_gradle),
    "build.gradle.kts": (5, _p_gradle),
    "settings.gradle": (6, _p_gradle),
    "settings.gradle.kts": (6, _p_gradle),
    "composer.json": (8, _p_composer),
    "Package.swift": (9, _p_swift),
    "setup.py": (10, _p_setup),
    "setup.cfg": (10, _p_setup),
    "Gemfile": (11, _p_ruby),
}
_SUFFIX = {".csproj": (7, _p_csproj), ".gemspec": (11, _p_ruby)}

_SKIP_PARTS = {"node_modules", ".git", "vendor", "target", "dist", "build", "__pycache__", ".ctxforge", "fixtures_skip"}


def _path_of(f) -> str:
    return (f if isinstance(f, str) else getattr(f, "path", str(f))).replace("\\", "/")


def detect_packages(root: str, files: Iterable) -> PackageMap:
    """Detect packages among ``files`` (repo-relative paths or SourceFile objects)."""
    paths = sorted({_path_of(f) for f in files})
    chosen: dict[str, tuple[int, str, object]] = {}
    for p in paths:
        parts = p.split("/")
        if any(x in _SKIP_PARTS for x in parts[:-1]):
            continue
        base = parts[-1]
        ent = _EXACT.get(base)
        if ent is None:
            for suf, e in _SUFFIX.items():
                if base.endswith(suf):
                    ent = e
                    break
        if ent is None:
            continue
        d = posixpath.dirname(p)
        cur = chosen.get(d)
        if cur is None or ent[0] < cur[0]:
            chosen[d] = (ent[0], p, ent[1])

    raws: list[_Raw] = []
    for d in sorted(chosen):
        _, rel, parser = chosen[d]
        r = parser(root, rel, d)  # type: ignore[operator]
        if r is None:
            # fall back to a lower-priority manifest in the same dir
            continue
        raws.append(r)
    # settings.gradle yields to build.gradle in sub dirs but both map to the same dir: one wins by priority.

    # gradle: settings.gradle include 'a', ':b:c' -> subproject dirs without own build file
    for r in list(raws):
        if r.kind == "gradle" and posixpath.basename(r.manifest).startswith("settings.gradle"):
            text = _read(root, r.manifest)
            for m in re.finditer(r"^\s*include\s*\(?([^\n]+)", text, re.M):
                for q in re.findall(r"['\"]:?([^'\"]+)['\"]", m.group(1)):
                    sd = _join(r.dir, q.replace(":", "/"))
                    if sd and not any(x.dir == sd for x in raws) and any(
                            pp.startswith(sd + "/") for pp in paths):
                        raws.append(_Raw(posixpath.basename(sd), sd, r.manifest, "gradle"))

    # Identical names in different manifests (python + npm "ctxforge") get unique ids.
    count: dict[str, int] = {}
    for r in raws:
        count[r.name] = count.get(r.name, 0) + 1
    uid: dict[int, str] = {}
    for r in raws:
        if count[r.name] > 1:
            same_kind = sum(1 for x in raws if x.name == r.name and x.kind == r.kind)
            uid[id(r)] = f"{r.name}@{r.kind}" if same_kind == 1 else f"{r.name}@{r.dir or '.'}"
        else:
            uid[id(r)] = r.name

    by_name: dict[str, _Raw] = {}
    by_dir: dict[str, _Raw] = {}
    for r in raws:
        by_name.setdefault(r.name, r)
        by_name.setdefault(_norm_py(r.name), r) if r.kind == "python" else None
        by_dir[r.dir] = r

    pkgs: list[Package] = []
    for r in raws:
        deps: list[str] = []

        def add(t: Optional[_Raw]) -> None:
            if t is not None and t is not r and uid[id(t)] not in deps:
                deps.append(uid[id(t)])

        for n in r.names:
            add(by_name.get(n) or by_name.get(_norm_py(n)))
        for pth in r.paths:
            t = by_dir.get(pth)
            if t is None:  # nearest package containing the path
                q = pth
                while q and t is None:
                    q = posixpath.dirname(q)
                    t = by_dir.get(q) if q else None
            add(t)
        pkgs.append(Package(uid[id(r)], r.dir, r.manifest, r.kind, sorted(deps), base=r.name))
    return PackageMap(pkgs)
