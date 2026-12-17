"""QA-002: python + npm packages sharing a name must be distinguishable."""
import json
import pytest

from ctxforge.api import Forge
from ctxforge.packages import AmbiguousPackage


@pytest.fixture()
def dup(tmp_path):
    (tmp_path / "py").mkdir()
    (tmp_path / "js").mkdir()
    (tmp_path / "py" / "pyproject.toml").write_text('[project]\nname = "ctxforge"\n', encoding="utf-8")
    (tmp_path / "py" / "a.py").write_text("def alpha_py():\n    return 1\n", encoding="utf-8")
    (tmp_path / "js" / "package.json").write_text(json.dumps({"name": "ctxforge"}), encoding="utf-8")
    (tmp_path / "js" / "b.js").write_text("function alphaJs() { return 1; }\n", encoding="utf-8")
    return Forge(str(tmp_path))


def test_unique_ids_and_resolution(dup):
    pm = dup.packages()
    names = sorted(p.name for p in pm.packages)
    assert names == ["ctxforge@npm", "ctxforge@python"]
    assert pm.resolve_name("ctxforge@npm").root_dir == "js"
    assert pm.resolve_name("py").kind == "python"
    with pytest.raises(AmbiguousPackage, match="ambiguous.*ctxforge@npm.*ctxforge@python"):
        pm.resolve_name("ctxforge")


def test_package_filter_by_kind_and_dir(dup):
    for sel, keep in (("ctxforge@python", "py/"), ("js", "js/")):
        out = dup.pack(query="alpha", budget=2000, package=sel)
        paths = {r.key.split("::")[0] for r in out.ranked}
        assert paths and all(p.startswith(keep) for p in paths), (sel, paths)


def test_ambiguous_package_error(dup):
    with pytest.raises(ValueError, match="ambiguous"):
        dup.pack(query="alpha", budget=2000, package="ctxforge")
