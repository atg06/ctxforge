# Contributing to ctxforge

Thanks for helping. This guide covers the development setup, running the tests, the feature ID convention, and how to add a language. For the design, read [ARCHITECTURE.md](ARCHITECTURE.md) first.

## Development setup

Requirements: Python 3.10 or newer, and git.

```bash
git clone <this-repo> ctxforge && cd ctxforge
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[dev]"          # pytest, regex backend only
pip install -e ".[dev,full]"     # adds tree-sitter and tiktoken
```

The core package has no runtime dependencies. `[full]` adds `tree-sitter-language-pack` and `tiktoken`. Both are optional: without them the regex parser and the approximate token counter are used.

Check the install:

```bash
python -m ctxforge --version
python -m ctxforge stats .
```

## Running the tests

```bash
python -m pytest -q
```

Run the suite once with and once without `[full]`. CI does both on Python 3.10 through 3.13 across Ubuntu, Windows, and macOS.

Rules for tests:

- Use only the fixtures under `tests/fixtures/` (`minirepo`, `polyglot`, `rankrepo`) or temporary repositories created through the `make_repo` fixture in `tests/conftest.py`.
- Do not depend on the network, on a git repository layout, or on files outside the test's own directory.
- The `backend` fixture runs parser tests against both tree-sitter and regex when both are available.
- Packer changes should keep the heuristic-versus-`pack_exact` comparison passing.

## Feature IDs (OZ-xxx)

Every feature and every fix is tracked by an ID in the form `OZ-NNN`, taken from the project plan in `ofis/`.

- Test files are named `tests/test_ozNNN_<area>.py`, so the ID tells you which feature a test covers.
- Commit messages and pull request titles start with the ID, for example `OZ-002: handle Go generics in regex backend`.
- A change that touches several features names all of them in the commit body.
- Do not reuse an ID. A follow-up to a finished feature gets a new ID.

## Code style

- Python 3.10 syntax, type hints on public functions.
- Modules are pure functions where possible. I/O belongs in `scanner`, `cache`, `rank.git_diff`, and the CLI.
- Line numbers are 1-based and inclusive. Paths are repository-relative with POSIX separators. See the conventions in `ctxforge/models.py`.
- User-visible text (CLI messages, reasons, rendered headers, documentation) is written in English.

## Adding a language

Symbol extraction for a language has four parts. Each one is a short edit.

1. **File extension.** Add the extension to `LANGUAGES` in `ctxforge/scanner.py`. This decides how a file is labelled. It does not make the language parsed.
2. **Supported list.** Add the language name to `SUPPORTED_LANGUAGES` in `ctxforge/parser.py`. Only listed languages get symbol, reference, and import extraction; others become whole-file candidates.
3. **Both backends.**
   - tree-sitter: `tree_sitter_language_pack.get_language(name)` must return a grammar for the name. Add node-type handling to `_TSExtractor` and make sure `_extract_treesitter` dispatches to it.
   - regex fallback: add keyword and builtin sets to `_KEYWORDS` and `_BUILTINS`, a comment and string mask if the syntax needs one (see `_build_mask_regex`), and declaration patterns to `_RegexScanner`, dispatched from `_extract_regex`.
4. **Import resolution.** If imports should link files, extend `_Resolver` so `ImportEdge.resolved_path` is set for project-local imports. External imports must stay `None`.

Then:

- Add a small sample project to `tests/fixtures/polyglot/` that covers classes or structs, methods, nested definitions, imports, and one deliberately broken file.
- Extend `tests/test_oz002_parser.py` with assertions on symbols and imports for the new language. The `backend` parametrization covers both parsers.
- Add a fixture or test showing that the language appears in `ctxforge stats` with the expected symbol count.
- Run the suite with and without `[full]`.

Bump the cache schema only if the stored `FileIndex` shape changes. A new language alone does not need it.

## Pull requests

1. Branch from `main`.
2. Keep the change to one feature ID where possible.
3. Run `python -m pytest -q` with and without `[full]`.
4. Update [ARCHITECTURE.md](ARCHITECTURE.md) if you change a formula, the packing loop, or the cache schema, and add an entry to [CHANGELOG.md](CHANGELOG.md).
5. Describe what you verified, including the commands you ran.

Continuous integration runs the test matrix on each push and pull request. It does not publish anything.
