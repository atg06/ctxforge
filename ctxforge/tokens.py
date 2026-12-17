"""Token counting (OZ-004).

``get_tokenizer("auto")`` returns an exact tiktoken counter when tiktoken is
installed AND its encoding file is already present in the local cache (we never
trigger a download); otherwise a fast regex-based approximate counter that is
calibrated to cl100k and deliberately errs on the *high* side so a token budget
is never exceeded because of undercounting.
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import tempfile
from functools import lru_cache
from typing import Optional, Protocol, runtime_checkable


@runtime_checkable
class Tokenizer(Protocol):
    name: str
    exact: bool

    def count(self, text: str) -> int:  # pragma: no cover - protocol
        ...


class TokenizerUnavailable(RuntimeError):
    """An explicitly requested tokenizer cannot be used offline."""


# ---------------------------------------------------------------- approximate
_PIECE = re.compile(
    r"""
    (?P<nl>[ \t]*(?:\r?\n[ \t]*)+)          # newline run incl. indentation
  | (?P<ws>[ \t\f\v]+)                       # horizontal whitespace run
  | (?P<num>\d+)                             # digits
  | (?P<word>[^\W\d_]+)                      # letters (unicode)
  | (?P<us>_+)                               # underscores
  | (?P<punct>[^\w\s])                       # single punctuation / symbol
  | (?P<other>.)                             # anything else
    """,
    re.VERBOSE | re.DOTALL,
)
_CAMEL = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[^A-Za-z]+")
_SAFETY = 1.04  # slight systematic overcount (code is denser than prose)


def _word_tokens(w: str) -> int:
    n = 0
    for part in _CAMEL.findall(w):
        if part.isascii():
            L = len(part)
            n += 1 if L <= 6 else math.ceil(L / 4)
        else:  # non-ASCII letters: ~2 tokens per char worst case, keep it cheap
            n += max(1, math.ceil(len(part) * 1.5))
    return n


def _approx_count(text: str) -> int:
    total = 0.0
    prev_punct = ""
    run = 0
    for m in _PIECE.finditer(text):
        kind = m.lastgroup
        tok = m.group()
        if kind == "word":
            total += _word_tokens(tok)
        elif kind == "num":
            total += math.ceil(len(tok) / 3)
        elif kind == "nl":
            # newline(s) + indentation: usually 1 token, 2 when indented
            total += 1 + (1 if tok[-1] in " \t" else 0)
        elif kind == "ws":
            nxt = text[m.end(): m.end() + 1]
            if len(tok) == 1:
                # single space merges into a following word/punct, not digits
                total += 1 if (nxt.isdigit() or nxt == "") else 0
            else:
                total += 1
        elif kind == "us":
            total += 1
        elif kind == "punct":
            if tok == prev_punct and m.start() == run:
                total += 0.5  # runs like ==== / ---- / //// merge ~2 per token
            else:
                total += 1
            prev_punct, run = tok, m.end()
            continue
        else:
            total += 2 if ord(tok) > 0x2E7F else 1
        prev_punct = ""
    return int(math.ceil(total * _SAFETY))


class ApproxTokenizer:
    name = "approx"
    exact = False

    def __init__(self, cache_size: int = 8192) -> None:
        self._cached = lru_cache(maxsize=cache_size)(self._raw)

    @staticmethod
    def _raw(text: str) -> int:
        return _approx_count(text)

    def count(self, text: str) -> int:
        if not text:
            return 0
        if len(text) > 50_000:  # don't pollute the LRU with huge blobs
            return _approx_count(text)
        return self._cached(text)


# -------------------------------------------------------------------- tiktoken
_ENC_URLS = {
    "cl100k_base": "https://openaipublic.blob.core.windows.net/encodings/cl100k_base.tiktoken",
    "o200k_base": "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken",
}


def _cache_dirs() -> list[str]:
    dirs = []
    for var in ("TIKTOKEN_CACHE_DIR", "DATA_GYM_CACHE_DIR"):
        v = os.environ.get(var)
        if v is not None:
            if v:
                dirs.append(v)
            break  # tiktoken honours the first one that is set
    else:
        dirs.append(os.path.join(tempfile.gettempdir(), "data-gym-cache"))
    return dirs


def _encoding_cached(enc: str) -> bool:
    url = _ENC_URLS.get(enc)
    if url is None:
        return False
    key = hashlib.sha1(url.encode()).hexdigest()
    return any(os.path.isfile(os.path.join(d, key)) for d in _cache_dirs())


class TiktokenTokenizer:
    exact = True

    def __init__(self, encoding: str = "cl100k_base", cache_size: int = 8192) -> None:
        import tiktoken  # may raise ImportError

        if not _encoding_cached(encoding):
            raise TokenizerUnavailable(f"tiktoken encoding {encoding!r} not in local cache")
        self._enc = tiktoken.get_encoding(encoding)
        self.name = f"tiktoken:{encoding}"
        self._cached = lru_cache(maxsize=cache_size)(self._raw)

    def _raw(self, text: str) -> int:
        return len(self._enc.encode(text, disallowed_special=()))

    def count(self, text: str) -> int:
        if not text:
            return 0
        if len(text) > 50_000:
            return self._raw(text)
        return self._cached(text)


_APPROX = ApproxTokenizer()
_AUTO: Optional[Tokenizer] = None


def get_tokenizer(name: str = "auto") -> Tokenizer:
    """Return a tokenizer.

    ``auto``: tiktoken cl100k if installed and cached locally, else approximate.
    ``approx``: always the regex counter. ``cl100k_base``/``o200k_base``/
    ``tiktoken``: exact, raising :class:`TokenizerUnavailable` if not possible.
    """
    global _AUTO
    if name == "approx":
        return _APPROX
    if name == "auto":
        if _AUTO is None:
            try:
                _AUTO = TiktokenTokenizer("cl100k_base")
            except Exception:  # ImportError, TokenizerUnavailable, anything odd
                _AUTO = _APPROX
        return _AUTO
    enc = "cl100k_base" if name == "tiktoken" else name
    if enc not in _ENC_URLS:
        raise ValueError(f"unknown tokenizer {name!r}")
    try:
        return TiktokenTokenizer(enc)
    except ImportError as e:
        raise TokenizerUnavailable("tiktoken is not installed") from e


def count_tokens(text: str, tokenizer: Optional[Tokenizer] = None) -> int:
    return (tokenizer or get_tokenizer("auto")).count(text)


def reset_auto_tokenizer() -> None:
    """Forget the memoised ``auto`` choice (used by tests)."""
    global _AUTO
    _AUTO = None
