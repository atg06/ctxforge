"""OZ-010: semantic search — lexicon, built-in embedding, external embedder, hybrid rank."""
import os
import sys
import time

import pytest

from ctxforge import embed, lexicon
from ctxforge.parser import build_index
from ctxforge.rank import BM25, RankConfig, rank, tokenize
from ctxforge.scanner import scan
from collections import Counter

AUTH = '''
def authenticate_user(username, password):
    """Verify the password of the account and start a session for the user."""
    token = make_session_token(username)
    return check_credentials(username, password) and token


def check_credentials(username, password):
    """Compare the password hash with the stored credential of the account."""
    return hash_password(password) == load_account(username)


def make_session_token(username):
    """Create a random session token for a user."""
    return username
'''
OTHER = '''
def parse_config(text):
    """Parse the configuration file into a settings dict."""
    return dict(line.split("=") for line in text.splitlines())


def render_table(rows):
    """Render rows as an aligned text table."""
    return "\\n".join(" | ".join(r) for r in rows)


def send_email(recipient, subject, body):
    """Send a mail message to the recipient through the smtp server."""
    return (recipient, subject, body)


def compute_checksum(data):
    """Compute the checksum digest of the data."""
    return sum(data) % 256


def retry_request(url, attempts):
    """Retry the http request with exponential backoff after a failure."""
    return url, attempts


def delete_account(username):
    """Remove the account and erase its stored data."""
    return username


def format_json(obj):
    """Pretty print an object as indented json text."""
    return str(obj)


def expire_entries(cache):
    """Drop cache entries whose ttl has passed."""
    return cache
'''


@pytest.fixture()
def repo(make_repo):
    return make_repo({"auth.py": AUTH, "util.py": OTHER, "login_page.py": "def render_login_form():\n    '''Show a form.'''\n    return 1\n"})


def _idx(root):
    return build_index(root, scan(root), backend="regex")


def _cfg(**kw):
    kw.setdefault("embed_persist", False)
    kw.setdefault("sem_min_nodes", 0)
    return RankConfig(**kw)


def _pos(items, needle):
    for i, it in enumerate(items):
        if needle in it.key:
            return i
    return 10 ** 6


@pytest.fixture(autouse=True)
def _fresh_memo():
    embed.clear_memo()
    yield
    embed.clear_memo()


# ------------------------------------------------------------------ lexicon
def test_lexicon_has_many_groups():
    assert len(lexicon.GROUPS) >= 300
    assert all(len(g) >= 2 for g in lexicon.GROUPS)


def test_expand_sign_in_reaches_authenticate():
    exp = lexicon.expand("sign in".split())
    assert tokenize("authenticate")[0] in exp and "login" in exp and "logon" in exp
    assert exp["login"] == (0.5, "sign in")


def test_expand_multiword_ttl_and_own_words_excluded():
    exp = lexicon.expand("time to live".split())
    assert {"ttl", "timeout"} <= set(exp)
    assert "time" not in exp and "live" not in exp


def test_expand_weight_and_limit():
    exp = lexicon.expand(["delete"], weight=0.3)
    assert "remov" in exp or "remove" in exp
    assert all(w <= 0.3 + 1e-9 for w, _ in exp.values())


def test_related_and_groups_for():
    assert "remove" in lexicon.related("delete")
    assert lexicon.groups_for("zzzqqq") == []
    assert lexicon.groups_for("login")


def test_bm25_weighted_terms():
    docs = {"a": Counter({"cat": 3}), "b": Counter({"dog": 3})}
    sc, _ = BM25(docs).score({"cat": 1.0, "dog": 0.5})
    assert sc["a"] > sc["b"] > 0


# ------------------------------------------------------------- embedding
def _docs():
    d = {}
    for i in range(30):
        d[f"a{i}"] = (["login", "user"], ["password", "token", "session"], ["auth", "credential"])
        d[f"b{i}"] = (["render", "table"], ["column", "row", "width"], ["text", "align"])
        d[f"c{i}"] = (["authenticate", "account"], ["password", "credential", "session"], ["token"])
    for i in range(70):
        d[f"d{i}"] = ([f"misc{i % 7}"], [f"noise{i % 5}", "helper"], [f"extra{i % 3}", "util"])
    return d


def test_builtin_is_deterministic_numpy():
    pytest.importorskip("numpy")
    m1, m2 = embed.fit_builtin(_docs()), embed.fit_builtin(_docs())
    assert m1.backend == "svd" and m1.terms == m2.terms
    import numpy as np
    assert np.allclose(m1.tv, m2.tv) and np.allclose(m1.dv, m2.dv)


def test_builtin_is_deterministic_pure_python(monkeypatch):
    monkeypatch.setattr(embed, "numpy_module", lambda: None)
    m1, m2 = embed.fit_builtin(_docs()), embed.fit_builtin(_docs())
    assert m1.backend == "ri" and embed.backend_name() == "ri"
    assert m1.tv == m2.tv and m1.dv == m2.dv


@pytest.mark.parametrize("pure", [False, True])
def test_cooccurring_terms_are_closer(monkeypatch, pure):
    if pure:
        monkeypatch.setattr(embed, "numpy_module", lambda: None)
    else:
        pytest.importorskip("numpy")
    m = embed.fit_builtin(_docs())
    assert m.term_sim("login", "authenticate") > m.term_sim("login", "table")
    assert m.term_sim("password", "credential") > m.term_sim("password", "width")


def test_query_vector_unknown_terms_and_scores():
    m = embed.fit_builtin(_docs())
    assert m.query_vector({"zzzunknown": 1.0}) is None
    sc = m.scores(m.query_vector({"login": 1.0}))
    assert sc["a0"] > sc["b0"]


# --------------------------------------------------------------- caching
def test_embedding_cache_roundtrip_and_invalidation(tmp_path):
    shas = [("a.py", "1"), ("b.py", "2")]
    built = []

    def docs():
        built.append(1)
        return _docs()

    m1 = embed.load_or_fit(str(tmp_path), shas, docs, persist=True)
    path = embed.model_path(str(tmp_path), m1.backend, embed.index_hash(shas, m1.backend))
    assert os.path.exists(path) and "embed-" in os.path.basename(path)
    assert not os.path.exists(tmp_path / ".ctxforge" / "index.sqlite")
    embed.clear_memo()
    before = dict(embed.STATS)
    m2 = embed.load_or_fit(str(tmp_path), shas, docs, persist=True)
    assert len(built) == 1 and embed.STATS["disk_hits"] == before["disk_hits"] + 1
    assert m2.terms == m1.terms
    # an index change (different file sha) -> recompute, stale file removed
    embed.clear_memo()
    shas2 = [("a.py", "1"), ("b.py", "CHANGED")]
    embed.load_or_fit(str(tmp_path), shas2, docs, persist=True)
    assert len(built) == 2 and not os.path.exists(path)
    files = [f for f in os.listdir(tmp_path / ".ctxforge") if f.startswith("embed-")]
    assert len(files) == 1


def test_persist_policy(tmp_path):
    shas = [("a.py", "1")]
    embed.load_or_fit(str(tmp_path), shas, _docs, persist=False)
    assert not (tmp_path / ".ctxforge").exists()
    embed.clear_memo()
    embed.load_or_fit(str(tmp_path), shas, _docs, persist=None)       # no .ctxforge yet -> no write
    assert not (tmp_path / ".ctxforge").exists()
    embed.clear_memo()
    (tmp_path / ".ctxforge").mkdir()
    embed.load_or_fit(str(tmp_path), shas, _docs, persist=None)
    assert any(f.startswith("embed-") for f in os.listdir(tmp_path / ".ctxforge"))


def test_corrupt_cache_file_is_ignored(tmp_path):
    shas = [("a.py", "1")]
    m = embed.load_or_fit(str(tmp_path), shas, _docs, persist=True)
    path = embed.model_path(str(tmp_path), m.backend, embed.index_hash(shas, m.backend))
    embed.clear_memo()
    with open(path, "wb") as fh:
        fh.write(b"garbage")
    m2 = embed.load_or_fit(str(tmp_path), shas, _docs, persist=True)
    assert m2.terms == m.terms


# --------------------------------------------------------- hybrid ranking
def test_sign_in_query_puts_authenticate_in_top3(repo):
    items = rank(_idx(repo), "sign in", config=_cfg())
    assert _pos(items, "authenticate_user") < 3


def test_semantic_reason_text(repo):
    items = rank(_idx(repo), "sign in", config=_cfg())
    it = next(i for i in items if i.key.endswith("::authenticate_user"))
    sem = [r for r in it.reasons if r.startswith("semantic match (")]
    assert sem, it.reasons
    assert "~ 'sign in'" in sem[0] and "authenticat" in sem[0]


def test_ttl_phrase_finds_expire(repo):
    items = rank(_idx(repo), "time to live of entries", config=_cfg())
    assert _pos(items, "expire_entries") < 3


def test_delete_synonym_finds_remove(repo):
    items = rank(_idx(repo), "erase the account", config=_cfg())
    assert _pos(items, "delete_account") < 3


def test_semantic_off_matches_legacy_lexical(repo):
    idx = _idx(repo)
    a = rank(idx, "parse config", config=_cfg(semantic="off"))
    b = rank(idx, "parse config", config=_cfg(semantic="off"))
    assert [i.key for i in a] == [i.key for i in b]
    assert not any(r.startswith("semantic") for i in a for r in i.reasons)
    assert _pos(a, "parse_config") == 0


def test_lexical_queries_not_degraded(repo):
    idx = _idx(repo)
    for q, want in [("parse config file", "parse_config"), ("render table", "render_table"),
                    ("compute checksum", "compute_checksum"), ("send email to recipient", "send_email")]:
        on = rank(idx, q, config=_cfg())
        off = rank(idx, q, config=_cfg(semantic="off"))
        assert _pos(off, want) == 0
        assert _pos(on, want) == 0, (q, [i.key for i in on[:4]])


def test_no_query_unaffected_by_semantic(repo):
    idx = _idx(repo)
    a = rank(idx, config=_cfg())
    b = rank(idx, config=_cfg(semantic="off"))
    assert [i.key for i in a] == [i.key for i in b]


def test_pure_python_fallback_still_ranks(repo, monkeypatch):
    monkeypatch.setattr(embed, "numpy_module", lambda: None)
    items = rank(_idx(repo), "sign in", config=_cfg())
    assert _pos(items, "authenticate_user") < 5
    assert embed.backend_name() == "ri"


# --------------------------------------------------------- external embedder
class FakeEmbedder:
    """Deterministic bag-of-concepts embedder; counts calls; never touches the network."""
    name = "fake-model"
    CONCEPTS = [("login", "authenticate", "password", "credentials"), ("table", "render"),
                ("email", "mail", "send"), ("checksum", "hash", "digest")]

    def __init__(self):
        self.doc_calls = 0
        self.texts = 0
        self.query_calls = 0

    def _vec(self, text):
        t = text.lower()
        return [float(sum(t.count(w) for w in grp)) + 0.01 for grp in self.CONCEPTS]

    def embed_documents(self, texts):
        self.doc_calls += 1
        self.texts += len(texts)
        return [self._vec(x) for x in texts]

    def embed_query(self, text):
        self.query_calls += 1
        return self._vec("login password" if "sign in" in text else text)


def test_fake_external_embedder_ranks_and_explains(repo):
    emb = FakeEmbedder()
    assert isinstance(emb, embed.Embedder)
    items = rank(_idx(repo), "sign in", config=_cfg(semantic="external", embedder=emb))
    assert _pos(items, "authenticate_user") < 3
    top = next(i for i in items if i.key.endswith("::authenticate_user"))
    assert any("embedding similarity [fake-model]" in r for r in top.reasons)
    assert emb.doc_calls == 1 and emb.query_calls == 1


def test_external_vectors_cached_by_sha(repo, tmp_path):
    root = str(tmp_path / "r")
    os.makedirs(root)
    texts = {"k1": "login password", "k2": "render table"}
    emb = FakeEmbedder()
    s1 = embed.external_scores(emb, "sign in", texts, root, persist=True)
    assert emb.texts == 2
    emb2 = FakeEmbedder()
    s2 = embed.external_scores(emb2, "sign in", texts, root, persist=True)
    assert emb2.texts == 0 and s1.keys() == s2.keys()
    assert all(abs(s1[k] - s2[k]) < 1e-4 for k in s1)
    # changed text -> only that one is re-embedded
    emb3 = FakeEmbedder()
    embed.external_scores(emb3, "sign in", {"k1": "login password", "k2": "email send"}, root, persist=True)
    assert emb3.texts == 1
    assert any(f.startswith("embed-ext-") for f in os.listdir(os.path.join(root, ".ctxforge")))


def test_external_unavailable_falls_back_silently(repo, monkeypatch):
    monkeypatch.setattr(embed, "load_external_embedder", lambda *a, **k: None)
    items = rank(_idx(repo), "sign in", config=_cfg(semantic="external"))
    assert _pos(items, "authenticate_user") < 3
    assert any(r.startswith("semantic match") and "embedding similarity" not in r
               for i in items for r in i.reasons)


def test_broken_external_embedder_falls_back(repo):
    class Boom(FakeEmbedder):
        def embed_documents(self, texts):
            raise RuntimeError("model missing")
    items = rank(_idx(repo), "sign in", config=_cfg(semantic="external", embedder=Boom()))
    assert _pos(items, "authenticate_user") < 3


def test_load_external_embedder_none_without_packages(monkeypatch):
    for m in ("fastembed", "sentence_transformers"):
        monkeypatch.setitem(sys.modules, m, None)      # import raises ImportError
    assert embed.load_external_embedder("some/model") is None


# --------------------------------------------------------------- performance
def test_builtin_fit_5000_symbols_under_budget():
    pytest.importorskip("numpy")
    import random
    r = random.Random(1)
    vocab = [f"w{i}" for i in range(1500)]
    docs = {}
    for i in range(5000):
        docs[f"s{i}"] = ([r.choice(vocab) for _ in range(2)], [r.choice(vocab) for _ in range(12)],
                         [r.choice(vocab) for _ in range(60)])
    t = time.perf_counter()
    m = embed.fit_builtin(docs)
    dt = time.perf_counter() - t
    assert len(m.keys) == 5000 and dt < 2.0, dt
