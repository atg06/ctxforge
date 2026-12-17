"""QA-002: adaptive semantic fusion keeps lexical precision."""
import dataclasses

from ctxforge.parser import build_index
from ctxforge.rank import RankConfig, rank, _smooth, _direct_coverage
from ctxforge.scanner import scan
from pathlib import Path

RANKREPO = str(Path(__file__).parent / "fixtures" / "rankrepo")


def test_smoothstep_bounds():
    assert _smooth(0.0, 0.6, 0.75) == 0.0
    assert _smooth(1.0, 0.6, 0.75) == 1.0
    assert 0.0 < _smooth(0.67, 0.6, 0.75) < 1.0
    assert _smooth(0.5, 0.7, 0.7) == 0.0


def test_adaptive_never_hurts_top_hit_of_exact_query():
    idx = build_index(RANKREPO, scan(RANKREPO), backend="regex")
    q = "handle request"
    on = rank(idx, q, config=RankConfig())
    off = rank(idx, q, config=dataclasses.replace(RankConfig(), adaptive=False))
    assert on and off
    assert on[0].key == off[0].key


def test_files_or_diff_context_disables_adaptation():
    idx = build_index(RANKREPO, scan(RANKREPO), backend="regex")
    f = sorted(idx.files)[0]
    a = rank(idx, "handle request", files=[f], config=RankConfig())
    b = rank(idx, "handle request", files=[f], config=dataclasses.replace(RankConfig(), adaptive=False))
    assert [(r.key, round(r.score, 9)) for r in a] == [(r.key, round(r.score, 9)) for r in b]
