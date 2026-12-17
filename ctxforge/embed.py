"""Semantic embeddings (OZ-010): offline built-in model + optional external model.

Built-in model (no network, learned from the repository itself)
    symbol "documents" (name parts, signature, docstring, body identifiers) ->
    term-term co-occurrence (same-symbol + sliding window over the head) -> PPMI ->
    truncated SVD (numpy; deterministic randomized SVD) or, without numpy, a pure
    Python random-indexing fallback (deterministic seed). Document vector = tf-idf
    weighted mean of term vectors (L2 normalised); query vector built the same way.

Persistence: ``<root>/.ctxforge/embed-<backend>-<hash>.npz|json`` (never inside the
SQLite index cache). The hash covers the set of (path, file sha1) pairs plus the
model parameters, so any index change recomputes it.

External model: any object implementing :class:`Embedder` (``embed_documents`` /
``embed_query``). :func:`load_external_embedder` wires fastembed or
sentence-transformers (``pip install ctxforge[embed]``) and silently returns None
when they or the model files are not available locally.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import random
import re
from collections import Counter
from dataclasses import dataclass
from typing import Callable, Iterable, Optional, Protocol, Sequence, runtime_checkable

MODEL_VERSION = "1"
DIM = 128
VOCAB_MAX = 3000
DOC_TERMS_MAX = 32
WINDOW = 3
SEED = 20260101
SVD_POWER = 1.0
RI_DIM = 128
RI_NNZ = 8
DEFAULT_EXTERNAL_MODEL = "BAAI/bge-small-en-v1.5"
CACHE_DIRNAME = ".ctxforge"

# a doc is (name_terms, head_terms, body_terms): name ~ weight 3, head (signature +
# docstring) ~ 2, body ~ 1 (sublinear)
Doc = tuple  # (list[str], list[str], list[str])


# ================================================================== numpy
def numpy_module():
    """numpy module or None (monkeypatch this in tests to force the pure path)."""
    try:
        import numpy  # type: ignore
        return numpy
    except Exception:
        return None


def backend_name() -> str:
    return "svd" if numpy_module() is not None else "ri"


# ================================================================= hashing
def index_hash(file_shas: Iterable[tuple[str, str]], extra: str = "") -> str:
    h = hashlib.sha1()
    h.update(f"{MODEL_VERSION}|{DIM}|{VOCAB_MAX}|{WINDOW}|{extra}".encode())
    for p, s in sorted(file_shas):
        h.update(b"\0" + p.encode("utf-8", "replace") + b"\0" + s.encode())
    return h.hexdigest()[:16]


# ============================================================ term weights
def _doc_weights(doc: Doc) -> dict[str, float]:
    name, head, body = doc
    w: dict[str, float] = {}
    for t in name:
        w[t] = w.get(t, 0.0) + 3.0
    for t in head:
        w[t] = w.get(t, 0.0) + 2.0
    c = Counter(body)
    for t, n in c.items():
        w[t] = w.get(t, 0.0) + 1.0 + math.log(n)
    return w


# ================================================================== model
class BuiltinModel:
    """Fitted built-in model. Use :func:`fit_builtin` / :func:`load_or_fit`."""

    def __init__(self, backend: str, terms: list[str], tv, idf: list[float],
                 keys: list[str], dv, hash_: str = "") -> None:
        self.backend = backend
        self.terms = terms
        self.tindex = {t: i for i, t in enumerate(terms)}
        self.tv = tv            # numpy (V,d) float32  |  list[list[float]]
        self.idf = idf
        self.keys = keys
        self.dv = dv            # numpy (N,d)  |  list[list[float]]
        self.hash = hash_
        self._np = backend == "svd"

    # ---- vectors
    def term_vector(self, term: str):
        i = self.tindex.get(term)
        return None if i is None else self.tv[i]

    def query_vector(self, weights: dict[str, float]):
        """tf-idf weighted mean of the known term vectors, L2 normalised; None if no term is known."""
        acc = None
        for t, w in weights.items():
            i = self.tindex.get(t)
            if i is None:
                continue
            c = w * self.idf[i]
            if self._np:
                v = self.tv[i] * c
                acc = v if acc is None else acc + v
            else:
                v = self.tv[i]
                acc = [c * x for x in v] if acc is None else [a + c * x for a, x in zip(acc, v)]
        if acc is None:
            return None
        if self._np:
            n = float((acc * acc).sum()) ** 0.5
            return None if n == 0 else acc / n
        n = math.sqrt(sum(x * x for x in acc))
        return None if n == 0 else [x / n for x in acc]

    def scores(self, qvec) -> dict[str, float]:
        """Cosine similarity of ``qvec`` with every document vector."""
        if qvec is None or not self.keys:
            return {}
        if self._np:
            s = self.dv @ qvec
            return {k: float(x) for k, x in zip(self.keys, s)}
        return {k: sum(a * b for a, b in zip(v, qvec)) for k, v in zip(self.keys, self.dv)}

    def term_sim(self, a: str, b: str) -> float:
        if a == b:
            return 1.0
        va, vb = self.term_vector(a), self.term_vector(b)
        if va is None or vb is None:
            return 0.0
        if self._np:
            return float(va @ vb)
        return sum(x * y for x, y in zip(va, vb))


# ----------------------------------------------------------------- fitting
def _select_vocab(docs: dict[str, Doc], weights: dict[str, dict[str, float]]):
    df: Counter = Counter()
    for w in weights.values():
        df.update(w.keys())
    n = max(1, len(docs))
    maxdf = n if n < 30 else 0.6 * n
    cand = [t for t, d in df.items() if d <= maxdf]
    cand.sort(key=lambda t: (-df[t], t))
    terms = sorted(cand[:VOCAB_MAX])
    idf = [math.log(1.0 + (n - df[t] + 0.5) / (df[t] + 0.5)) for t in terms]
    return terms, idf, df


def _pairs(docs: dict[str, Doc], weights, tindex):
    """Yield per-doc (ids, wts) of the strongest DOC_TERMS_MAX in-vocab terms, and
    window pairs over the head sequence."""
    for k in sorted(docs):
        w = weights[k]
        items = [(t, v) for t, v in w.items() if t in tindex]
        if len(items) > DOC_TERMS_MAX:
            items.sort(key=lambda x: (-x[1], x[0]))
            items = items[:DOC_TERMS_MAX]
        else:
            items.sort()
        yield k, [tindex[t] for t, _ in items], [v for _, v in items]


def _window_pairs(doc: Doc, tindex):
    seq = [tindex[t] for t in (list(doc[0]) + list(doc[1])) if t in tindex]
    for i, a in enumerate(seq):
        for d in range(1, WINDOW + 1):
            if i + d < len(seq) and seq[i + d] != a:
                yield a, seq[i + d]


def _fit_np(np, docs, weights, terms, idf, tindex):
    V = len(terms)
    A, B, W = [], [], []
    iu_cache: dict[int, tuple] = {}
    per_doc: dict[str, tuple] = {}
    for k, ids, wts in _pairs(docs, weights, tindex):
        per_doc[k] = (ids, wts)
        m = len(ids)
        if m < 2:
            continue
        iu = iu_cache.get(m)
        if iu is None:
            iu = iu_cache[m] = np.triu_indices(m, 1)
        a = np.asarray(ids, dtype=np.int64)
        w = np.asarray(wts, dtype=np.float64)
        A.append(a[iu[0]]); B.append(a[iu[1]]); W.append(w[iu[0]] * w[iu[1]] / 6.0)
    wa, wb = [], []
    for k in sorted(docs):
        for a, b in _window_pairs(docs[k], tindex):
            wa.append(a); wb.append(b)
    if wa:
        A.append(np.asarray(wa, dtype=np.int64)); B.append(np.asarray(wb, dtype=np.int64))
        W.append(np.full(len(wa), 2.0))
    C = np.zeros((V, V), dtype=np.float32)
    if A:
        a = np.concatenate(A); b = np.concatenate(B); w = np.concatenate(W)
        lo, hi = np.minimum(a, b), np.maximum(a, b)
        flat = np.bincount(lo * V + hi, weights=w, minlength=V * V)
        C = flat.reshape(V, V).astype(np.float32)
        C = C + C.T
    # PPMI with context-distribution smoothing (0.75)
    tot = float(C.sum())
    tv = np.zeros((V, 1), dtype=np.float32)
    if tot > 0:
        row = C.sum(1)
        col = C.sum(0) ** 0.75
        col = col / col.sum() * tot
        with np.errstate(divide="ignore", invalid="ignore"):
            pmi = np.log((C * tot) / (np.outer(row, col) + 1e-12) + 1e-12)
        pmi[C <= 0] = 0.0
        np.maximum(pmi, 0.0, out=pmi)
        P = pmi.astype(np.float32)
        k = max(1, min(DIM, V - 1))
        rng = np.random.RandomState(SEED)
        Om = rng.standard_normal((V, k + 8)).astype(np.float32)
        Y = P @ Om
        for _ in range(2):
            Q, _r = np.linalg.qr(Y)
            Y = P @ (P.T @ Q)
        Q, _r = np.linalg.qr(Y)
        Bm = Q.T @ P
        Ub, S, _vt = np.linalg.svd(Bm, full_matrices=False)
        U = (Q @ Ub)[:, :k]
        # sign convention for determinism: largest-magnitude entry of each column positive
        sg = np.sign(U[np.abs(U).argmax(0), np.arange(U.shape[1])])
        sg[sg == 0] = 1
        U = U * sg
        E = U * (S[:k] ** SVD_POWER)[None, :]
        nrm = np.linalg.norm(E, axis=1, keepdims=True)
        nrm[nrm == 0] = 1.0
        tv = (E / nrm).astype(np.float32)
        tv[(row == 0)] = 0.0
    idf_a = np.asarray(idf, dtype=np.float32)
    keys = sorted(docs)
    d = tv.shape[1]
    dv = np.zeros((len(keys), d), dtype=np.float32)
    for r, k in enumerate(keys):
        ids, wts = per_doc.get(k, ([], []))
        if not ids:
            continue
        ia = np.asarray(ids)
        c = (np.asarray(wts, dtype=np.float32) * idf_a[ia])[:, None]
        v = (tv[ia] * c).sum(0)
        n = float(np.linalg.norm(v))
        if n > 0:
            dv[r] = v / n
    return tv, keys, dv


def _index_vec(term: str):
    r = random.Random(hashlib.md5(f"{SEED}:{term}".encode()).hexdigest())
    pos = r.sample(range(RI_DIM), RI_NNZ)
    return [(p, 1.0 if r.random() < 0.5 else -1.0) for p in pos]


def _fit_py(docs, weights, terms, idf, tindex):
    """Random-indexing fallback: term vector = sum over its documents of the
    (idf weighted) sum of index vectors of the document's terms."""
    iv = [_index_vec(t) for t in terms]
    T = [[0.0] * RI_DIM for _ in terms]
    per_doc: dict[str, tuple] = {}
    for k, ids, wts in _pairs(docs, weights, tindex):
        per_doc[k] = (ids, wts)
        if not ids:
            continue
        D = [0.0] * RI_DIM
        for i, w in zip(ids, wts):
            c = w * idf[i]
            for p, s in iv[i]:
                D[p] += c * s
        for i, w in zip(ids, wts):
            Ti = T[i]
            cw = w / (sum(wts) or 1.0)
            T[i] = [a + cw * b for a, b in zip(Ti, D)]
    tv = []
    for v in T:
        n = math.sqrt(sum(x * x for x in v))
        tv.append([x / n for x in v] if n > 0 else v)
    keys = sorted(docs)
    dv = []
    for k in keys:
        ids, wts = per_doc.get(k, ([], []))
        acc = [0.0] * RI_DIM
        for i, w in zip(ids, wts):
            c = w * idf[i]
            acc = [a + c * x for a, x in zip(acc, tv[i])]
        n = math.sqrt(sum(x * x for x in acc))
        dv.append([x / n for x in acc] if n > 0 else acc)
    return tv, keys, dv


def fit_builtin(docs: dict[str, Doc], hash_: str = "") -> BuiltinModel:
    """Fit the built-in model on ``docs`` ({key: (name, head, body) term lists})."""
    weights = {k: _doc_weights(d) for k, d in docs.items()}
    terms, idf, _df = _select_vocab(docs, weights)
    tindex = {t: i for i, t in enumerate(terms)}
    np = numpy_module()
    if not terms:
        return BuiltinModel("svd" if np is not None else "ri", [], [] if np is None else np.zeros((0, 1), np.float32),
                            [], sorted(docs), [] if np is None else np.zeros((len(docs), 1), np.float32), hash_)
    if np is not None:
        tv, keys, dv = _fit_np(np, docs, weights, terms, idf, tindex)
        return BuiltinModel("svd", terms, tv, idf, keys, dv, hash_)
    tv, keys, dv = _fit_py(docs, weights, terms, idf, tindex)
    return BuiltinModel("ri", terms, tv, idf, keys, dv, hash_)


# ------------------------------------------------------------- persistence
def cache_dir(root: str) -> str:
    return os.path.join(os.path.abspath(root), CACHE_DIRNAME)


def model_path(root: str, backend: str, hash_: str) -> str:
    ext = "npz" if backend == "svd" else "json"
    return os.path.join(cache_dir(root), f"embed-{backend}-{hash_}.{ext}")


def _tmp_name(path: str) -> str:
    """Unique temp name: concurrent writers (threads / processes) must not share one."""
    return f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"


def _rm_quiet(p) -> None:
    if p:
        try:
            os.remove(p)
        except OSError:
            pass


def save_model(m: BuiltinModel, path: str) -> bool:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = _tmp_name(path)
        if m.backend == "svd":
            np = numpy_module()
            with open(tmp, "wb") as fh:
                np.savez_compressed(fh, terms=np.array(m.terms, dtype=str), tv=m.tv,
                                    idf=np.asarray(m.idf, dtype=np.float32),
                                    keys=np.array(m.keys, dtype=str), dv=m.dv,
                                    hash=np.array([m.hash], dtype=str))
        else:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"terms": m.terms, "tv": [[round(x, 5) for x in v] for v in m.tv],
                           "idf": [round(x, 5) for x in m.idf], "keys": m.keys,
                           "dv": [[round(x, 5) for x in v] for v in m.dv], "hash": m.hash}, fh,
                          separators=(",", ":"))
        os.replace(tmp, path)
        tmp = ""
        # drop stale models of the same backend
        d, base = os.path.split(path)
        prefix = base.rsplit("-", 1)[0] + "-"
        for f in os.listdir(d):
            if f.startswith(prefix) and f != base and f.endswith((".npz", ".json")):
                try:
                    os.remove(os.path.join(d, f))
                except OSError:
                    pass
        _ensure_gitignore(d)
        return True
    except Exception:
        _rm_quiet(locals().get("tmp"))
        return False


def _ensure_gitignore(d: str) -> None:
    gi = os.path.join(d, ".gitignore")
    if not os.path.exists(gi):
        try:
            with open(gi, "w", encoding="utf-8") as fh:
                fh.write("*\n")
        except OSError:
            pass


def load_model(path: str, backend: str) -> Optional[BuiltinModel]:
    try:
        if backend == "svd":
            np = numpy_module()
            with np.load(path, allow_pickle=False) as z:
                return BuiltinModel("svd", [str(x) for x in z["terms"]], z["tv"], [float(x) for x in z["idf"]],
                                    [str(x) for x in z["keys"]], z["dv"], str(z["hash"][0]))
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        return BuiltinModel("ri", d["terms"], d["tv"], d["idf"], d["keys"], d["dv"], d.get("hash", ""))
    except Exception:
        return None


_MEMO: dict[tuple, BuiltinModel] = {}
_MEMO_MAX = 4
STATS = {"fits": 0, "disk_hits": 0, "memo_hits": 0}


def load_or_fit(root: Optional[str], file_shas: Iterable[tuple[str, str]],
                docs_fn: Callable[[], dict[str, Doc]], persist: Optional[bool] = None) -> BuiltinModel:
    """Return the model for this file set: memo -> disk -> fit.

    ``persist``: None = write only if ``<root>/.ctxforge`` already exists, True =
    create it, False = never touch the disk."""
    backend = backend_name()
    h = index_hash(file_shas, backend)
    mk = (backend, h)
    m = _MEMO.get(mk)
    if m is not None:
        STATS["memo_hits"] += 1
        return m
    path = model_path(root, backend, h) if root else None
    if path and persist is not False and os.path.exists(path):
        m = load_model(path, backend)
        if m is not None and m.hash == h:
            STATS["disk_hits"] += 1
            _remember(mk, m)
            return m
    m = fit_builtin(docs_fn(), h)
    STATS["fits"] += 1
    if path and persist is not False and (persist or os.path.isdir(cache_dir(root))):
        save_model(m, path)
    _remember(mk, m)
    return m


_MEMO_LOCK = threading.Lock()


def _remember(k: tuple, m: BuiltinModel) -> None:
    with _MEMO_LOCK:
        while len(_MEMO) >= _MEMO_MAX:
            _MEMO.pop(next(iter(_MEMO)), None)
        _MEMO[k] = m


def clear_memo() -> None:
    with _MEMO_LOCK:
        _MEMO.clear()


# =========================================================== external model
@runtime_checkable
class Embedder(Protocol):
    name: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


class FastEmbedder:
    """fastembed (ONNX) adapter; CPU or CUDA when onnxruntime offers it."""

    def __init__(self, model: str, allow_download: bool = False) -> None:
        from fastembed import TextEmbedding  # type: ignore
        self.name = f"fastembed:{model}"
        providers = None
        try:
            import onnxruntime as ort  # type: ignore
            av = ort.get_available_providers()
            if "CUDAExecutionProvider" in av:
                providers = ["CUDAExecutionProvider", "CPUExecutionProvider"]
        except Exception:
            pass
        kw: dict = {}
        if providers:
            kw["providers"] = providers
        if not allow_download:
            kw["local_files_only"] = True
        self._m = TextEmbedding(model_name=model, **kw)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [list(map(float, v)) for v in self._m.embed(texts)]

    def embed_query(self, text: str) -> list[float]:
        q = getattr(self._m, "query_embed", None)
        gen = q(text) if q else self._m.embed([text])
        return [float(x) for x in next(iter(gen))]


class SentenceTransformerEmbedder:
    def __init__(self, model: str, allow_download: bool = False) -> None:
        from sentence_transformers import SentenceTransformer  # type: ignore
        self.name = f"sentence-transformers:{model}"
        dev = "cpu"
        try:
            import torch  # type: ignore
            if torch.cuda.is_available():
                dev = "cuda"
        except Exception:
            pass
        self._m = SentenceTransformer(model, device=dev, local_files_only=not allow_download)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [list(map(float, v)) for v in self._m.encode(texts, normalize_embeddings=True)]

    def embed_query(self, text: str) -> list[float]:
        return [float(x) for x in self._m.encode([text], normalize_embeddings=True)[0]]


def load_external_embedder(model: Optional[str] = None, allow_download: Optional[bool] = None) -> Optional[Embedder]:
    """fastembed, then sentence-transformers; None if neither is installed or the
    model is not available locally (downloads only with ``allow_download`` or
    ``CTXFORGE_EMBED_ALLOW_DOWNLOAD=1``). Never raises."""
    model = model or os.environ.get("CTXFORGE_EMBED_MODEL") or DEFAULT_EXTERNAL_MODEL
    if allow_download is None:
        allow_download = _env_flag("CTXFORGE_EMBED_ALLOW_DOWNLOAD")
    for cls in (FastEmbedder, SentenceTransformerEmbedder):
        try:
            return cls(model, allow_download)
        except BaseException as e:  # noqa: BLE001 - missing package, missing model, no network...
            if isinstance(e, (KeyboardInterrupt, SystemExit)):
                raise
    return None


def external_doc_text(kind: str, name: str, signature: str, docstring: str, body: str, path: str) -> str:
    parts = [f"{kind} {name} ({path})", signature]
    if docstring:
        parts.append(docstring.strip()[:400])
    if body:
        parts.append(body[:600])
    return "\n".join(p for p in parts if p)[:1400]


def _sha(model: str, text: str) -> str:
    return hashlib.sha1((model + "\0" + text).encode("utf-8", "replace")).hexdigest()


def _vec_cache_path(root: str, model: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", model).strip("-").lower()[:40] or "model"
    ext = "npz" if numpy_module() is not None else "json"
    return os.path.join(cache_dir(root), f"embed-ext-{slug}.{ext}")


def _load_vec_cache(path: str) -> dict[str, list[float]]:
    alt = [path, path.rsplit(".", 1)[0] + ".npz", path.rsplit(".", 1)[0] + ".json"]
    for p in alt:
        if not os.path.exists(p):
            continue
        try:
            if p.endswith(".npz"):
                np = numpy_module()
                with np.load(p, allow_pickle=False) as z:
                    return {str(k): v for k, v in zip(z["keys"], z["vecs"])}
            with open(p, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            continue
    return {}


def _save_vec_cache(path: str, cache: dict) -> None:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = _tmp_name(path)
        if path.endswith(".npz"):
            np = numpy_module()
            keys = sorted(cache)
            with open(tmp, "wb") as fh:
                np.savez_compressed(fh, keys=np.array(keys, dtype=str),
                                    vecs=np.asarray([cache[k] for k in keys], dtype=np.float32))
        else:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({k: [round(float(x), 5) for x in v] for k, v in cache.items()}, fh, separators=(",", ":"))
        os.replace(tmp, path)
        _ensure_gitignore(os.path.dirname(path))
    except Exception:
        _rm_quiet(locals().get("tmp"))


def _normalize(v: Sequence[float]) -> list[float]:
    n = math.sqrt(sum(float(x) * float(x) for x in v))
    return [float(x) / n for x in v] if n > 0 else [float(x) for x in v]


def external_scores(embedder: Embedder, query: str, texts: dict[str, str], root: Optional[str] = None,
                    persist: Optional[bool] = None) -> dict[str, float]:
    """Cosine similarity between the query and each ``texts[key]``. Document
    vectors are cached by sha1(model + text) (memory always, disk per ``persist``)."""
    name = getattr(embedder, "name", type(embedder).__name__)
    path = _vec_cache_path(root, name) if root else None
    use_disk = bool(path) and persist is not False and (persist or os.path.isdir(cache_dir(root)))
    cache = _load_vec_cache(path) if use_disk else {}
    keysha = {k: _sha(name, t) for k, t in texts.items()}
    missing = sorted({s: k for k, s in keysha.items() if s not in cache}.items())
    if missing:
        order = [k for _s, k in missing]
        vecs = embedder.embed_documents([texts[k] for k in order])
        for (s, _k), v in zip(missing, vecs):
            cache[s] = _normalize(v)
        if use_disk:
            live = set(keysha.values())
            _save_vec_cache(path, {s: v for s, v in cache.items() if s in live})
    q = _normalize(embedder.embed_query(query))
    np = numpy_module()
    out: dict[str, float] = {}
    if np is not None and keysha:
        ks = sorted(keysha)
        M = np.asarray([cache[keysha[k]] for k in ks], dtype=np.float32)
        s = M @ np.asarray(q, dtype=np.float32)
        return {k: float(x) for k, x in zip(ks, s)}
    for k, s in keysha.items():
        out[k] = sum(a * b for a, b in zip(cache[s], q))
    return out
