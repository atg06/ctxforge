"""OZ-004: token counting."""
import os
import re
import sys
import time

import pytest

from ctxforge import tokens
from ctxforge.tokens import (ApproxTokenizer, Tokenizer, TokenizerUnavailable,
                             count_tokens, get_tokenizer, reset_auto_tokenizer)

CODE = '''
def compute_total(items, tax_rate=0.18):
    """Return the total including tax."""
    total = sum(i.price * i.qty for i in items)
    return round(total * (1 + tax_rate), 2)


class OrderProcessor(BaseProcessor):
    def processOrder(self, order_id: int) -> bool:
        if order_id == 12345:
            return True
        return False
'''
PROSE = "The quick brown fox jumps over the lazy dog. " * 5


@pytest.fixture
def offline(monkeypatch, tmp_path):
    """tiktoken 'installed' but with an empty cache dir -> must fall back."""
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path / "empty"))
    reset_auto_tokenizer()
    yield
    reset_auto_tokenizer()


def test_oz004_approx_empty_and_nonempty():
    t = get_tokenizer("approx")
    assert t.count("") == 0
    assert t.count("x") >= 1


def test_oz004_protocol_conformance():
    t = get_tokenizer("approx")
    assert isinstance(t, Tokenizer)
    assert t.name == "approx" and t.exact is False


def test_oz004_fallback_is_fast_and_silent(offline, capsys):
    t0 = time.perf_counter()
    t = get_tokenizer("auto")
    n = t.count(CODE)
    assert time.perf_counter() - t0 < 1.0
    assert t.name == "approx" and n > 0
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""


def test_oz004_fallback_when_tiktoken_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "tiktoken", None)  # import -> ImportError
    reset_auto_tokenizer()
    t0 = time.perf_counter()
    t = get_tokenizer("auto")
    assert time.perf_counter() - t0 < 1.0
    assert t.name == "approx"
    reset_auto_tokenizer()


def test_oz004_explicit_exact_unavailable_raises(offline):
    with pytest.raises(TokenizerUnavailable):
        get_tokenizer("cl100k_base")


def test_oz004_unknown_name():
    with pytest.raises(ValueError):
        get_tokenizer("nope")


def test_oz004_auto_is_memoised(offline):
    assert get_tokenizer("auto") is get_tokenizer("auto")


def test_oz004_no_network_attempt(offline, monkeypatch):
    import socket

    def boom(*a, **k):
        raise AssertionError("network used")

    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    assert get_tokenizer("auto").count(CODE) > 0


def test_oz004_encoding_cache_detection(monkeypatch, tmp_path):
    import hashlib

    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path))
    assert not tokens._encoding_cached("cl100k_base")
    key = hashlib.sha1(tokens._ENC_URLS["cl100k_base"].encode()).hexdigest()
    (tmp_path / key).write_text("x")
    assert tokens._encoding_cached("cl100k_base")
    assert not tokens._encoding_cached("unknown_enc")


def test_oz004_monotone_in_concatenation():
    t = get_tokenizer("approx")
    a, b = CODE, PROSE
    assert t.count(a + b) >= max(t.count(a), t.count(b))
    assert t.count(a * 3) > t.count(a)


def test_oz004_never_below_known_cl100k_counts():
    # true cl100k counts (known): hello world=2, 'def foo(a, b):'=6
    t = get_tokenizer("approx")
    assert t.count("hello world") >= 2
    assert t.count("def foo(a, b):") >= 6


def test_oz004_conservative_lower_bound_on_code():
    t = get_tokenizer("approx")
    words = len(re.findall(r"\w+", CODE))
    puncts = len(re.findall(r"[^\w\s]", CODE))
    # every word and most punctuation costs >= 1 token in real BPE: stay above
    assert t.count(CODE) >= words + puncts // 2


def test_oz004_reasonable_upper_bound():
    t = get_tokenizer("approx")
    for s in (CODE, PROSE):
        assert t.count(s) <= len(s) + 2
    # prose ~ 1.3 tokens/word in cl100k; stay within 2x of the word count
    assert t.count(PROSE) <= 2 * len(PROSE.split())


def test_oz004_identifier_splitting():
    t = get_tokenizer("approx")
    assert t.count("getHTTPResponseCodeFromServer") > t.count("get")
    assert t.count("12345678901234") > t.count("123")


def test_oz004_whitespace_and_unicode():
    t = get_tokenizer("approx")
    assert t.count("\n\n\n") >= 1
    assert t.count("    " * 5) >= 1
    assert t.count("çalışma günü İstanbul") >= 3
    assert t.count("日本語のテキスト") >= 4


def test_oz004_lru_cache_hit_returns_same():
    t = ApproxTokenizer(cache_size=4)
    a = t.count(CODE)
    assert t.count(CODE) == a
    assert t._cached.cache_info().hits >= 1


def test_oz004_large_text_fast():
    t = get_tokenizer("approx")
    big = CODE * 400
    t0 = time.perf_counter()
    n = t.count(big)
    assert time.perf_counter() - t0 < 2.0 and n > 10_000


def test_oz004_count_tokens_helper(offline):
    assert count_tokens("a b c") == get_tokenizer("auto").count("a b c")
    assert count_tokens("a b c", get_tokenizer("approx")) > 0
