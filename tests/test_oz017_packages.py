"""OZ-017: monorepo package detection + package-aware ranking."""
from pathlib import Path

import pytest

from ctxforge.packages import PackageMap, detect_packages
from ctxforge.parser import build_index
from ctxforge.rank import RankConfig, rank
from ctxforge.scanner import scan

FIX = Path(__file__).parent / "fixtures"
MONO = str(FIX / "monorepo")
RANKREPO = str(FIX / "rankrepo")


@pytest.fixture(scope="module")
def mono_files():
    return scan(MONO)


@pytest.fixture(scope="module")
def pmap(mono_files):
    return detect_packages(MONO, mono_files)


@pytest.fixture(scope="module")
def midx(mono_files):
    return build_index(MONO, mono_files, backend="regex")


def test_detects_expected_packages(pmap):
    names = {p.name for p in pmap.packages}
    assert {"@acme/ui", "@acme/api-client", "web", "acme_billing", "acme-core",
            "example.com/acme/gen", "example.com/acme/shared", "crate-a", "crate-b"} <= names


def test_unnamed_workspace_roots_are_not_packages(pmap):
    # root Cargo.toml is workspace only; root package.json has a name though
    assert pmap.get("root-mono") is not None
    assert all(p.manifest != "Cargo.toml" for p in pmap.packages)


def test_kinds(pmap):
    assert pmap.get("@acme/ui").kind == "npm"
    assert pmap.get("acme_billing").kind == "python"
    assert pmap.get("acme-core").kind == "python"
    assert pmap.get("example.com/acme/gen").kind == "go"
    assert pmap.get("crate-a").kind == "cargo"


def test_root_dirs_and_manifest(pmap):
    p = pmap.get("@acme/ui")
    assert p.root_dir == "packages/ui" and p.manifest == "packages/ui/package.json"
    assert pmap.get("crate-b").root_dir == "crates/b"


def test_package_of_nearest(pmap):
    assert pmap.package_of("packages/ui/src/button.ts").name == "@acme/ui"
    assert pmap.package_of("apps/web/src/main.ts").name == "web"
    assert pmap.package_of("services/billing/billing/invoice.py").name == "acme_billing"
    assert pmap.package_of("crates/a/src/lib.rs").name == "crate-a"


def test_package_of_root_fallback_and_symbol_id(pmap):
    assert pmap.package_of("README.md").name == "root-mono"
    assert pmap.package_of("packages/ui/src/button.ts::renderButton").name == "@acme/ui"


def test_package_of_none_without_root_manifest():
    pm = PackageMap([])
    assert pm.package_of("a/b.py") is None
    assert not pm


def test_npm_workspace_deps(pmap):
    assert pmap.get("@acme/api-client").deps == ["@acme/ui"]
    assert pmap.get("web").deps == ["@acme/api-client", "@acme/ui"]
    assert pmap.get("@acme/ui").deps == []  # react is external


def test_python_deps_normalised(pmap):
    assert pmap.get("acme_billing").deps == ["acme-core"]


def test_go_replace_dep(pmap):
    assert pmap.get("example.com/acme/gen").deps == ["example.com/acme/shared"]


def test_cargo_path_dep(pmap):
    assert pmap.get("crate-a").deps == ["crate-b"]
    assert pmap.get("crate-b").deps == []


def test_graph_and_dependents(pmap):
    g = pmap.graph()
    assert g["web"] == ["@acme/api-client", "@acme/ui"]
    assert pmap.dependents_of("@acme/ui") == ["@acme/api-client", "web"]


def test_resolve_name_by_dir(pmap):
    assert pmap.resolve_name("packages/ui").name == "@acme/ui"
    assert pmap.resolve_name("nope") is None


def test_other_manifests(make_repo):
    root = make_repo({
        "svc/pom.xml": "<project xmlns='http://maven.apache.org/POM/4.0.0'><parent><artifactId>p</artifactId></parent>"
                       "<artifactId>svc-core</artifactId><dependencies><dependency><artifactId>svc-util</artifactId>"
                       "</dependency></dependencies></project>",
        "util/pom.xml": "<project><artifactId>svc-util</artifactId></project>",
        "App/App.csproj": "<Project><ItemGroup><ProjectReference Include=\"..\\Lib\\Lib.csproj\" /></ItemGroup></Project>",
        "Lib/Lib.csproj": "<Project></Project>",
        "php/composer.json": '{"name": "acme/php", "require": {"acme/other": "*"}}',
        "php2/composer.json": '{"name": "acme/other"}',
        "rb/x.gemspec": "Gem::Specification.new do |s|\n s.name = 'xgem'\nend\n",
        "sw/Package.swift": 'let package = Package(name: "SwiftPkg", dependencies: [.package(path: "../sw2")])',
        "sw2/Package.swift": 'let package = Package(name: "Other")',
        "py/setup.py": "from setuptools import setup\nsetup(name='oldpkg', version='1')\n",
        "g/build.gradle": "dependencies { implementation project(':h') }",
        "g/settings.gradle": "rootProject.name = 'gee'\ninclude ':h'\n",
        "g/h/build.gradle": "",
    })
    pm = detect_packages(root, ["svc/pom.xml", "util/pom.xml", "App/App.csproj", "Lib/Lib.csproj",
                                "php/composer.json", "php2/composer.json", "rb/x.gemspec",
                                "sw/Package.swift", "sw2/Package.swift", "py/setup.py",
                                "g/build.gradle", "g/settings.gradle", "g/h/build.gradle"])
    assert pm.get("svc-core").deps == ["svc-util"] and pm.get("svc-core").kind == "maven"
    assert pm.get("App").deps == ["Lib"] and pm.get("App").kind == "dotnet"
    assert pm.get("acme/php").deps == ["acme/other"]
    assert pm.get("xgem").kind == "ruby"
    assert pm.get("SwiftPkg").deps == ["Other"]
    assert pm.get("oldpkg").kind == "python"
    assert pm.get("h") is not None and pm.package_of("g/h/x.java").name == "h"


def test_skips_node_modules(make_repo):
    root = make_repo({"package.json": '{"name": "r"}',
                      "node_modules/x/package.json": '{"name": "x"}'})
    pm = detect_packages(root, ["package.json", "node_modules/x/package.json"])
    assert [p.name for p in pm.packages] == ["r"]


def test_malformed_manifests_do_not_crash(make_repo):
    root = make_repo({"a/package.json": "{not json", "b/pyproject.toml": "[[[", "c/go.mod": "garbage"})
    pm = detect_packages(root, ["a/package.json", "b/pyproject.toml", "c/go.mod"])
    assert len(pm) == 0


# ------------------------------------------------------------------ ranking
def _keys(items):
    return [i.key for i in items]


def _label_rank(midx, pmap, **kw):
    cfg = RankConfig(package_map=pmap, **kw)
    return rank(midx, "format label", config=cfg)


def test_filter_package_and_direct_deps(midx, pmap):
    items = _label_rank(midx, pmap, package="@acme/api-client")
    pkgs = {pmap.package_of(i.key).name for i in items}
    assert pkgs <= {"@acme/api-client", "@acme/ui"}
    assert "@acme/api-client" in pkgs and "@acme/ui" in pkgs


def test_filter_excludes_dependents(midx, pmap):
    items = _label_rank(midx, pmap, package="@acme/ui")
    assert {pmap.package_of(i.key).name for i in items} == {"@acme/ui"}


def test_filter_by_directory(midx, pmap):
    items = _label_rank(midx, pmap, package="packages/ui")
    assert items and all(i.key.startswith("packages/ui") for i in items)


def test_filter_unknown_package_empty(midx, pmap):
    assert _label_rank(midx, pmap, package="does-not-exist") == []


def test_boost_changes_scores_and_adds_reason(midx, pmap):
    base = rank(midx, "renderButton", config=RankConfig(package_map=pmap, same_package_boost=1.0, semantic="off"))
    boosted = rank(midx, "renderButton", config=RankConfig(package_map=pmap, same_package_boost=2.0, semantic="off"))
    bs = {i.key: i.score for i in base}
    gs = {i.key: i.score for i in boosted}
    ui = "packages/ui/src/button.ts::renderButton"
    assert gs[ui] > bs[ui]
    other = "crates/a/src/lib.rs::run_a"
    if other in bs:
        assert gs[other] == pytest.approx(bs[other])
    item = next(i for i in boosted if i.key == ui)
    assert any(r == "same package: @acme/ui" for r in item.reasons)
    assert not any("same package" in r for r in next(i for i in base if i.key == ui).reasons)


def test_boost_prefers_seed_package_on_ties(midx, pmap):
    items = rank(midx, "format label", files=["packages/ui/src/button.ts"],
                 config=RankConfig(package_map=pmap))
    order = _keys(items)
    ui = order.index("packages/ui/src/button.ts::formatLabel")
    other = order.index("packages/api-client/src/client.ts::formatLabel")
    assert ui < other


def test_no_package_map_is_inert(midx):
    a = rank(midx, "format label")
    b = rank(midx, "format label", config=RankConfig(same_package_boost=3.0, package="web"))
    assert [(i.key, i.score, i.reasons) for i in a] == [(i.key, i.score, i.reasons) for i in b]


def test_single_package_repo_unchanged(make_repo):
    root = make_repo({"package.json": '{"name": "solo"}',
                      "src/a.js": "export function foo(){ return bar(); }\n",
                      "src/b.js": "export function bar(){ return 1; }\n"})
    files = scan(root)
    idx = build_index(root, files, backend="regex")
    pm = detect_packages(root, files)
    assert len(pm) == 1
    base = rank(idx, "foo bar")
    with_map = rank(idx, "foo bar", config=RankConfig(package_map=pm, package="solo"))
    assert [(i.key, i.score, i.reasons) for i in base] == [(i.key, i.score, i.reasons) for i in with_map]


def test_existing_repo_unchanged_with_map(tmp_path):
    files = scan(RANKREPO)
    idx = build_index(RANKREPO, files, backend="regex")
    pm = detect_packages(RANKREPO, files)
    a = rank(idx, "token budget")
    b = rank(idx, "token budget", config=RankConfig(package_map=pm))
    assert [(i.key, i.score) for i in a] == [(i.key, i.score) for i in b]


def test_default_boost_value():
    assert RankConfig().same_package_boost == 1.25
    assert RankConfig().package is None and RankConfig().package_map is None
