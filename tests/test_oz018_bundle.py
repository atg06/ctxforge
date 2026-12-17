"""OZ-018: shareable index bundles."""
import gzip
import json
import shutil
from pathlib import Path

import pytest

from ctxforge import bundle as B
from ctxforge import cache as C
from ctxforge.scanner import scan

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def repo(tmp_path):
    dst = tmp_path / "repo"
    shutil.copytree(FIX / "polyglot", dst)
    return dst


@pytest.fixture
def exported(repo, tmp_path):
    out = tmp_path / "out" / "idx.ctxbundle"
    info = B.export_bundle(str(repo), str(out))
    return repo, out, info


def _rewrite(path, fn):
    doc = json.loads(gzip.open(path, "rb").read().decode())
    fn(doc)
    with gzip.open(path, "wb") as fh:
        fh.write(json.dumps(doc).encode())


def _clone(repo, tmp_path, name="clone"):
    dst = tmp_path / name
    shutil.copytree(repo, dst, ignore=shutil.ignore_patterns(".ctxforge"))
    return dst


def _load(root):
    return C.load_or_build(str(root), scan(str(root)))


def test_export_info(exported):
    repo, out, info = exported
    assert out.exists() and info.file_count > 0
    assert info.format_version == B.BUNDLE_FORMAT_VERSION
    assert len(info.content_sha256) == 64
    again = B.bundle_info(str(out))
    assert again.content_sha256 == info.content_sha256
    assert set(again.files) == set(info.files)


def test_roundtrip_all_hits(exported, tmp_path):
    repo, out, info = exported
    clone = _clone(repo, tmp_path)
    st = B.import_bundle(str(clone), str(out))
    assert st.imported == info.file_count and st.verified
    idx, cs = _load(clone)
    assert cs.misses == 0 and cs.hits == info.file_count
    ref, _ = _load(repo)
    assert sorted(idx.files) == sorted(ref.files)
    assert [s.id for s in idx.all_symbols()] == [s.id for s in ref.all_symbols()]


def test_changed_file_is_miss(exported, tmp_path):
    repo, out, info = exported
    clone = _clone(repo, tmp_path)
    target = sorted(info.files)[0]
    with open(clone / target, "a", encoding="utf-8") as fh:
        fh.write("\n# changed\n")
    st = B.import_bundle(str(clone), str(out))
    assert st.skipped_changed == 1 and target in st.skipped_paths
    _, cs = _load(clone)
    assert cs.misses == 1


def test_missing_local_file_skipped(exported, tmp_path):
    repo, out, info = exported
    clone = _clone(repo, tmp_path)
    (clone / sorted(info.files)[0]).unlink()
    st = B.import_bundle(str(clone), str(out))
    assert st.skipped_missing == 1 and st.imported == info.file_count - 1


def test_corrupt_gzip_rejected(tmp_path, repo):
    bad = tmp_path / "bad.ctxbundle"
    bad.write_bytes(b"this is not gzip")
    with pytest.raises(B.BundleError):
        B.import_bundle(str(repo), str(bad))
    with pytest.raises(B.BundleError):
        B.bundle_info(str(bad))


def test_bad_json_rejected(tmp_path, repo):
    bad = tmp_path / "bad.ctxbundle"
    with gzip.open(bad, "wb") as fh:
        fh.write(b"{not json")
    with pytest.raises(B.BundleError):
        B.import_bundle(str(repo), str(bad))


def test_missing_file_rejected(tmp_path, repo):
    with pytest.raises(B.BundleError):
        B.import_bundle(str(repo), str(tmp_path / "nope.ctxbundle"))


def test_content_tamper_rejected(exported, tmp_path):
    repo, out, info = exported
    def tamper(doc):
        p = sorted(doc["index"])[0]
        doc["index"][p]["raw"].append(["evil", [], 1])
    _rewrite(out, tamper)
    clone = _clone(repo, tmp_path)
    with pytest.raises(B.BundleError, match="content_sha256"):
        B.import_bundle(str(clone), str(out))


def test_dotdot_path_rejected(exported, tmp_path):
    repo, out, info = exported
    def evil(doc):
        p = sorted(doc["index"])[0]
        doc["index"]["../evil.py"] = doc["index"].pop(p)
        doc["manifest"]["files"]["../evil.py"] = doc["manifest"]["files"].pop(p)
    _rewrite(out, evil)
    with pytest.raises(B.BundleError, match="Unsafe path"):
        B.import_bundle(str(_clone(repo, tmp_path)), str(out))


@pytest.mark.parametrize("bad", ["/etc/passwd", "C:/x.py", "a\\b.py", "a/../../b.py", "a//b.py"])
def test_unsafe_paths_rejected(bad):
    with pytest.raises(B.BundleError):
        B._safe_path(bad)


def test_safe_path_ok():
    assert B._safe_path("src/a/b.py") == "src/a/b.py"


def test_version_mismatch_rejected(exported, tmp_path):
    repo, out, _ = exported
    _rewrite(out, lambda d: d["manifest"].update(ctxforge_version="0.0.0-other"))
    with pytest.raises(B.BundleError, match="re-export"):
        B.import_bundle(str(_clone(repo, tmp_path)), str(out))


def test_format_version_mismatch_rejected(exported, tmp_path):
    repo, out, _ = exported
    _rewrite(out, lambda d: d["manifest"].update(format_version=99))
    with pytest.raises(B.BundleError, match="format version"):
        B.import_bundle(str(_clone(repo, tmp_path)), str(out))


def test_no_absolute_paths_or_env(exported):
    repo, out, _ = exported
    text = gzip.open(out, "rb").read().decode()
    assert str(repo) not in text
    assert str(repo.parent) not in text
    doc = json.loads(text)
    for p in doc["index"]:
        assert not p.startswith("/") and ":" not in p and ".." not in p.split("/")
        assert doc["index"][p]["fi"]["file"]["abs_path"] == ""


def test_export_is_deterministic_content(exported, tmp_path):
    repo, out, info = exported
    info2 = B.export_bundle(str(repo), str(tmp_path / "again.ctxbundle"))
    assert info2.content_sha256 == info.content_sha256


def test_deep_json_rejected(tmp_path, repo):
    bad = tmp_path / "deep.ctxbundle"
    with gzip.open(bad, "wb") as fh:
        fh.write(b"[" * 5000 + b"]" * 5000)
    with pytest.raises(B.BundleError, match="nested"):
        B.import_bundle(str(repo), str(bad))


def test_size_limit(monkeypatch, exported, tmp_path):
    repo, out, _ = exported
    monkeypatch.setattr(B, "MAX_UNCOMPRESSED_BYTES", 100)
    with pytest.raises(B.BundleError, match="size"):
        B.bundle_info(str(out))


def test_manifest_mismatch_rejected(exported, tmp_path):
    repo, out, _ = exported
    _rewrite(out, lambda d: d["manifest"].update(file_count=1))
    with pytest.raises(B.BundleError, match="Manifest"):
        B.import_bundle(str(_clone(repo, tmp_path)), str(out))
