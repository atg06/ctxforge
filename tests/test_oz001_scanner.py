from ctxforge.scanner import IgnoreMatcher, detect_language, scan


def paths(root, **kw):
    return [f.path for f in scan(root, **kw)]


def test_minirepo_exact(minirepo):
    assert paths(minirepo) == [
        ".ctxignore", ".gitignore", "README.md", "src/main.py", "src/pkg/.gitignore",
        "src/pkg/util.py", "src/secret.txt", "svc/run.go", "web/app.ts",
    ]


def test_default_excludes(minirepo):
    p = paths(minirepo)
    assert not any("node_modules" in x for x in p)
    assert "yarn.lock" not in p and "web/bundle.min.js" not in p


def test_binary_skipped(minirepo):
    assert "assets/logo.png" not in paths(minirepo)


def test_nested_gitignore_dir_pattern(minirepo):
    p = paths(minirepo)
    assert "src/pkg/gen/auto.py" not in p and "src/pkg/scratch.tmp" not in p


def test_root_anchored(minirepo):
    p = paths(minirepo)
    assert "secret.txt" not in p and "src/secret.txt" in p


def test_ctxignore(minirepo):
    assert "notes.txt" not in paths(minirepo)


def test_languages(minirepo):
    langs = {f.path: f.language for f in scan(minirepo)}
    assert langs["src/main.py"] == "python"
    assert langs["web/app.ts"] == "typescript"
    assert langs["svc/run.go"] == "go"
    assert langs["README.md"] == "markdown"


def test_detect_language_table():
    assert detect_language("a.tsx") == "tsx"
    assert detect_language("a.JS") == "javascript"
    assert detect_language("a.rb") == "ruby"
    assert detect_language("a.cpp") == "cpp"
    assert detect_language("Makefile") == "other"


def test_deterministic_sorted(minirepo):
    a = paths(minirepo)
    assert a == sorted(a) and a == paths(minirepo)


def test_negation(make_repo):
    r = make_repo({".gitignore": "*.log\n!keep.log\n", "a.log": "x", "keep.log": "y", "b.txt": "z"})
    assert paths(r) == [".gitignore", "b.txt", "keep.log"]


def test_cannot_reinclude_inside_ignored_dir(make_repo):
    r = make_repo({".gitignore": "out/\n!out/keep.txt\n", "out/keep.txt": "x", "a.txt": "y"})
    assert "out/keep.txt" not in paths(r)


def test_double_star(make_repo):
    r = make_repo({".gitignore": "**/tmp/**\na/**/z.txt\n",
                   "tmp/x.txt": "1", "q/tmp/y.txt": "1", "a/z.txt": "1", "a/b/c/z.txt": "1",
                   "a/b/ok.txt": "1"})
    assert paths(r) == [".gitignore", "a/b/ok.txt"]


def test_dir_only_pattern_does_not_match_file(make_repo):
    r = make_repo({".gitignore": "build2/\n", "build2": "i am a file", "x/build2/a.txt": "1", "x/ok.txt": "1"})
    p = paths(r)
    assert "build2" in p and "x/build2/a.txt" not in p


def test_nested_gitignore_negation_overrides_parent(make_repo):
    r = make_repo({".gitignore": "*.txt\n", "sub/.gitignore": "!a.txt\n", "sub/a.txt": "1", "sub/b.txt": "1"})
    p = paths(r)
    assert "sub/a.txt" in p and "sub/b.txt" not in p


def test_pattern_with_middle_slash_is_anchored(make_repo):
    r = make_repo({".gitignore": "doc/gen.txt\n", "doc/gen.txt": "1", "x/doc/gen.txt": "1"})
    p = paths(r)
    assert "doc/gen.txt" not in p and "x/doc/gen.txt" in p


def test_comments_and_blank_lines():
    m = IgnoreMatcher(["# c", "", "  ", "a.txt", "\\#lit"])
    assert m.decide("a.txt", False) is True
    assert m.decide("#lit", False) is True
    assert m.decide("c", False) is None


def test_char_class_and_question():
    m = IgnoreMatcher(["f?.[ab]"])
    assert m.decide("fx.a", False) and m.decide("d/fy.b", False)
    assert not m.decide("fx.c", False)


def test_max_file_bytes(make_repo):
    r = make_repo({"big.txt": "a" * 1000, "small.txt": "a"})
    assert paths(r, max_file_bytes=100) == ["small.txt"]


def test_include_exclude(minirepo):
    assert paths(minirepo, include=["*.py"]) == ["src/main.py", "src/pkg/util.py"]
    p = paths(minirepo, include=["*.py"], exclude=["src/pkg/"])
    assert p == ["src/main.py"]


def test_binary_by_nonprintable_ratio(make_repo):
    r = make_repo({"b.dat": bytes(range(1, 32)) * 20, "t.txt": "hello\n"})
    assert paths(r) == ["t.txt"]


def test_sha1_size_and_read_text(minirepo):
    f = {x.path: x for x in scan(minirepo)}["src/main.py"]
    assert len(f.sha1) == 40 and f.size > 0
    assert "def add" in f.read_text()
