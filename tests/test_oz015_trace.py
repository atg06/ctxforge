import json
import shutil
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ctxforge import trace as T
from ctxforge.api import Forge
from ctxforge.trace import TraceStore

FIX = Path(__file__).parent / "fixtures" / "minirepo"


@pytest.fixture
def repo(tmp_path):
    dst = tmp_path / "repo"
    shutil.copytree(FIX, dst)
    return str(dst)


@pytest.fixture
def out(repo):
    return Forge(repo, use_cache=False).pack(query="main", budget=400)


def test_disabled_by_default(repo, out, monkeypatch):
    monkeypatch.delenv("CTXFORGE_TRACE", raising=False)
    st = TraceStore(repo)
    assert st.record(out, query="main") is None
    assert not (Path(repo) / ".ctxforge").exists()


def test_env_zero_disables(repo, out, monkeypatch):
    monkeypatch.setenv("CTXFORGE_TRACE", "0")
    assert TraceStore(repo).record(out) is None


def test_env_one_enables(repo, out, monkeypatch):
    monkeypatch.setenv("CTXFORGE_TRACE", "1")
    tid = TraceStore(repo).record(out, query="main")
    assert tid and (Path(repo) / ".ctxforge" / "traces").is_dir()


def test_record_and_get(repo, out):
    st = TraceStore(repo, enabled=True)
    tid = st.record(out, source="cli", query="main", files=["src\\main.py"], budget=400,
                    format="markdown", duration_ms=12.3, extra={"k": 1})
    t = st.get_trace(tid)
    assert t["id"] == tid and t["source"] == "cli" and t["query"] == "main"
    assert t["files"] == ["src/main.py"] and t["budget"] == 400
    assert t["used_tokens"] == out.result.used_tokens
    assert t["ctxforge_version"] and t["ts"].endswith("+00:00")
    assert len(t["items"]) == len(out.result.items)
    it = t["items"][0]
    assert set(it) == {"key", "resolution", "tokens", "score", "reasons"} and len(it["reasons"]) <= 3
    assert it["resolution"] in ("full", "signature", "name")
    assert t["extra"] == {"k": 1}
    assert len(t["dropped_top"]) <= 20


def test_file_layout_jsonl(repo, out):
    st = TraceStore(repo, enabled=True)
    st.record(out)
    st.record(out)
    files = list((Path(repo) / ".ctxforge" / "traces").glob("*.jsonl"))
    assert len(files) == 1
    assert datetime.strptime(files[0].stem, "%Y-%m-%d")
    lines = files[0].read_text().splitlines()
    assert len(lines) == 2 and all(json.loads(x)["id"] for x in lines)


def test_ids_sortable_unique(repo, out):
    st = TraceStore(repo, enabled=True)
    ids = [st.record(out) for _ in range(5)]  # same-ms records must still be ordered
    assert len(set(ids)) == 5 and ids == sorted(ids)
    assert [r["id"] for r in st.list_traces()] == ids[::-1]


def test_bad_source(repo, out):
    with pytest.raises(ValueError):
        TraceStore(repo, enabled=True).record(out, source="bogus")


def test_no_source_leak(repo):
    f = Forge(repo, use_cache=False)
    o = f.pack(query="main", budget=2000)
    st = TraceStore(repo, enabled=True)
    st.record(o, query="main", diff_summary="diff --git a/src/main.py b/src/main.py\n--- a/src/main.py\n+++ b/src/main.py\n@@ -1,0 +2,2 @@\n+SECRET_LINE_XYZ = 1\n+more\n")
    blob = "".join(p.read_text() for p in (Path(repo) / ".ctxforge" / "traces").glob("*.jsonl"))
    assert "SECRET_LINE_XYZ" not in blob
    # no body line of any packed text appears in the trace
    checked = 0
    for c, r in o.result.items:
        for ln in c.texts.get(r, "").splitlines():
            ln = ln.strip()
            if len(ln) > 25 and ln not in c.key and ln not in " ".join(c.reasons):
                assert ln not in blob
                checked += 1
    assert checked > 0
    assert '"text"' not in blob


def test_diff_summary_ranges_only(repo, out):
    st = TraceStore(repo, enabled=True)
    tid = st.record(out, diff_summary={"src/main.py": [(3, 9), (20, 22)], "x.py": []})
    assert st.get_trace(tid)["diff"] == {"src/main.py": [[3, 9], [20, 22]]}


def test_list_filters_and_order(repo, out):
    st = TraceStore(repo, enabled=True)
    a = st.record(out, source="cli")
    b = st.record(out, source="mcp")
    c = st.record(out, source="cli")
    assert [t["id"] for t in st.list_traces()] == [c, b, a]
    assert [t["id"] for t in st.list_traces(source="mcp")] == [b]
    assert len(st.list_traces(limit=2)) == 2
    assert len(st.list_traces(since="1h")) == 3
    assert st.list_traces(since=datetime.now(timezone.utc) + timedelta(hours=1)) == []


def test_get_prefix_and_missing(repo, out):
    st = TraceStore(repo, enabled=True)
    tid = st.record(out)
    assert st.get_trace(tid[:12])["id"] == tid
    assert st.get_trace("nope") is None


def _fake(items, dropped, used=0, budget=100, q="q"):
    return {"id": "x" + q, "query": q, "budget": budget, "used_tokens": used, "stats": {},
            "items": [{"key": k, "resolution": r, "tokens": t, "score": 1.0, "reasons": []} for k, r, t in items],
            "dropped_top": [{"key": k, "score": s} for k, s in dropped]}


def test_diff_traces():
    a = _fake([("a", "full", 50), ("b", "signature", 10)], [], used=60, q="one")
    b = _fake([("a", "signature", 8), ("c", "full", 30)], [], used=38, q="two")
    d = T.diff_traces(a, b)
    assert [i["key"] for i in d["added"]] == ["c"]
    assert [i["key"] for i in d["removed"]] == ["b"]
    assert d["changed"][0]["key"] == "a" and (d["changed"][0]["from"], d["changed"][0]["to"]) == ("full", "signature")
    assert d["token_delta"] == -22 and d["query_changed"]
    text = T.format_diff(d)
    assert "+ c" in text and "- b" in text and "~ a" in text and "-22" in text


def test_diff_real_traces(repo):
    f = Forge(repo, use_cache=False)
    st = TraceStore(repo, enabled=True)
    a = st.record(f.pack(query="main", budget=300), query="main")
    b = st.record(f.pack(query="main", budget=3000), query="main")
    d = st.diff_traces(a, b)
    assert d["tokens_b"] >= d["tokens_a"] and d["a"] == a and d["b"] == b


def test_why_missing(repo):
    f = Forge(repo, use_cache=False)
    o = f.pack(query="main", budget=150)
    st = TraceStore(repo, enabled=True)
    t = st.get_trace(st.record(o, query="main"))
    sel = t["items"][0]["key"]
    assert T.why_missing(t, sel)["status"] == "selected"
    if t["dropped_top"]:
        k = t["dropped_top"][0]["key"]
        w = T.why_missing(t, k)
        assert w["status"] == "dropped" and w["dropped_rank"] == 1 and "budget" in w["message"]
    w = st.why_missing(t, "no/such.py::ghost")
    assert w["status"] == "not_found" and "not a candidate" in w["message"]


def test_format_trace(repo, out):
    st = TraceStore(repo, enabled=True)
    t = st.get_trace(st.record(out, query="main", files=["src/main.py"]))
    s = T.format_trace(t)
    assert t["id"] in s and "query: main" in s and "selected (" in s and t["items"][0]["key"] in s


def test_prune_by_age_and_size(repo, out):
    st = TraceStore(repo, enabled=True)
    st.record(out)
    d = st.dir
    old = (datetime.now(timezone.utc) - timedelta(days=40)).strftime("%Y-%m-%d")
    mid = (datetime.now(timezone.utc) - timedelta(days=5)).strftime("%Y-%m-%d")
    (d / f"{old}.jsonl").write_text('{"id":"a"}\n')
    (d / f"{mid}.jsonl").write_text("x" * 600_000 + "\n")
    removed = st.prune(max_days=30, max_mb=50)
    assert removed == [f"{old}.jsonl"]
    removed = st.prune(max_days=30, max_mb=0.5)
    assert f"{mid}.jsonl" in removed and len(st.list_traces()) == 1


def test_prune_empty_store(repo):
    assert TraceStore(repo, enabled=True).prune() == []


def test_concurrent_append(repo, out):
    st = TraceStore(repo, enabled=True)
    ids, errs = [], []

    def work():
        try:
            for _ in range(10):
                ids.append(st.record(out, query="q" * 200))
        except Exception as e:  # pragma: no cover
            errs.append(e)

    ts = [threading.Thread(target=work) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and len(set(ids)) == 80
    raw = [ln for p in st.dir.glob("*.jsonl") for ln in p.read_text().splitlines()]
    assert len(raw) == 80 and all(json.loads(x) for x in raw)


def test_corrupt_line_skipped(repo, out):
    st = TraceStore(repo, enabled=True)
    tid = st.record(out)
    p = next(st.dir.glob("*.jsonl"))
    with open(p, "a") as fh:
        fh.write("{broken\n")
    assert [t["id"] for t in st.list_traces()] == [tid]


def test_fixtures_untouched(repo, out):
    TraceStore(repo, enabled=True).record(out)
    assert not (FIX / ".ctxforge").exists()
