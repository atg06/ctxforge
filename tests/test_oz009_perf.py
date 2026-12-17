"""OZ-009: package re-exports, performance guard on a synthetic big repo, JSON fill."""
import subprocess
import sys
import time

import pytest

from ctxforge.tokens import get_tokenizer


def test_top_level_reexports():
    import ctxforge
    from ctxforge import Forge, PackOutput, RankConfig, Resolution
    from ctxforge.api import Forge as F2, PackOutput as P2
    from ctxforge.models import Resolution as R2
    from ctxforge.rank import RankConfig as C2

    assert (Forge, PackOutput, RankConfig, Resolution) == (F2, P2, C2, R2)
    for n in ("Forge", "PackOutput", "RankConfig", "Resolution"):
        assert n in ctxforge.__all__
    with pytest.raises(AttributeError):
        ctxforge.DoesNotExist  # noqa: B018


def test_reexport_in_fresh_interpreter():
    code = "from ctxforge import Forge, PackOutput, RankConfig, Resolution; import ctxforge.cli, ctxforge.render"
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr


def _mod(i: int) -> str:
    out = [f'"""module {i}: parses header values and cookie expiration."""', ""]
    for j in range(6):
        out += [
            f"def parse_header_{i}_{j}(raw, strict=False):",
            f'    """Parse header {j} of module {i}."""',
            "    items = []",
            "    for line in raw.splitlines():",
            f"        items.append(line.strip().lower() + 'x{j}')",
            f"    return helper_{i}(items)",
            "",
        ]
    out += [f"def helper_{i}(items):", "    return [i for i in items if i]", "",
            f"class Handler{i}:", f'    """Handler number {i}."""',
            "    def run(self, data):", f"        return parse_header_{i}_0(data)", ""]
    return "\n".join(out)


@pytest.fixture(scope="module")
def bigrepo(tmp_path_factory):
    root = tmp_path_factory.mktemp("bigrepo")
    for i in range(300):
        d = root / f"pkg{i % 10}"
        d.mkdir(exist_ok=True)
        (d / f"mod{i}.py").write_text(_mod(i))
    return str(root)


def test_big_repo_time_limit(bigrepo):
    from ctxforge import Forge
    f = Forge(bigrepo, backend="regex", use_cache=False)
    t0 = time.perf_counter()
    out = f.pack("parse header cookie expiration", budget=8000)
    dt = time.perf_counter() - t0
    assert dt < 5.0, f"pack took {dt:.2f}s"
    assert 0 < out.tokens <= 8000
    assert get_tokenizer("auto").count(out.text) <= 8000
    t0 = time.perf_counter()
    out2 = f.pack("handler run data", budget=4000)       # index already in memory
    assert time.perf_counter() - t0 < 3.0
    assert out2.tokens <= 4000


@pytest.mark.parametrize("query", ["parse header", "handler run data", "cookie expiration helper"])
def test_json_fill_ratio(bigrepo, query):
    from ctxforge import Forge
    f = Forge(bigrepo, backend="regex", use_cache=False)
    out = f.pack(query, budget=8000, format="json")
    assert out.tokens <= 8000
    assert get_tokenizer("auto").count(out.text) == out.tokens
    assert out.tokens >= 0.90 * 8000, f"json fill {out.tokens / 8000:.2%}"


@pytest.mark.parametrize("fmt", ["markdown", "xml", "json"])
def test_budget_guarantee_formats(bigrepo, fmt):
    from ctxforge import Forge
    f = Forge(bigrepo, backend="regex", use_cache=False)
    for b in (500, 1500, 3000):
        out = f.pack("parse header", budget=b, format=fmt)
        assert out.tokens <= b
