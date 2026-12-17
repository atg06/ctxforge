# Changelog

All notable changes to this project are documented here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [0.2.0] - 2026-12-17

### Added

- Semantic search: offline built-in embedding learned from the repository plus a code-synonym lexicon (`--semantic auto|off|builtin|external`, optional `[embed]` extra for external models).
- Qualified reference resolution (`self.`/`this.` methods, import aliases, `module.function`, receiver type hints).
- Symbol extraction for C#, PHP, Kotlin, Swift, C, C++, and Ruby.
- Monorepo support: package detection, same-package ranking boost, `--package` filter, `ctxforge packages`.
- `ctxforge watch` (live index, optional `--serve-mcp`), `ctxforge bench`, `ctxforge trace list|show|diff|why|prune`, `ctxforge index export|import|info`, `explain -f json`, `--trace`.
- MCP tools `find_symbol`, `list_packages`, `trace_recent`; `semantic` and `package` parameters; live index by default (`--no-live` to disable).
- Python API: `Forge(semantic=, embed_model=, live=, trace=)`, `package=` on `pack`/`rank`/`explain`/`repo_map`, `Forge.packages()`, `Forge.close()`, structured `explain(as_dict=True)`.
- VS Code extension 0.2.0: explain table from `explain -f json` (unselected candidates greyed out), `python -m ctxforge` / `py -m ctxforge` fallback, `ctxforge.semantic` and `ctxforge.package` settings.

### Changed

- `stats` reports packages, resolved-reference ratio, and embedding status.
- Caches written by 0.1.x are rebuilt automatically (the cache is versioned).

### Security

- Git revision option injection: a revision beginning with `-` is rejected before it reaches `git diff`, so it cannot be read as an option such as `--output=FILE`.
- Bundle path validation: `index import` and `index info` reject absolute paths and `..` components, cap JSON nesting depth and uncompressed size, and never execute bundle contents.
- `git diff` now also runs with `--no-textconv`, so a repository's textconv drivers cannot run commands while a diff is read.
- Thread-safe caches: the embedding memo is guarded by a lock, and temporary files are named per thread and process so concurrent writers do not share one.

## [0.1.0] - 2026-12-17

Initial release.

### Added

- Repository scanner honoring nested `.gitignore` and `.ctxignore`, with built-in excludes for dependency folders, lock files, and minified bundles, and binary-file detection.
- Symbol parser for Python, JavaScript, TypeScript, TSX, Go, Rust, and Java. Extracts definitions, signatures, docstring summaries, line ranges, references, and imports. Uses tree-sitter when the `full` extra is installed and a regex backend otherwise.
- Symbol graph over files, symbols, references, and resolved imports.
- Relevance ranking: BM25 over camelCase and snake_case aware tokens, personalized PageRank seeded by the query, by `--files`, or by changed lines from `--diff` and `--diff-file`, and a structural importance term.
- Budget packer: multiple-choice knapsack over NAME, SIGNATURE, and FULL resolutions, with convex-hull greedy, local search, and containment handling. The output is guaranteed to fit the token budget as counted by the selected tokenizer.
- Token counting with an approximate counter by default and exact tiktoken counts when the encoding is already cached locally.
- Incremental SQLite index cache under `.ctxforge/`, keyed by path, size, mtime, and SHA-1, with schema and backend checks.
- Output formats: markdown, xml, and json.
- CLI commands `pack`, `map`, `explain`, and `stats`, with `--query`, `--diff`, `--diff-file`, `--files`, `--budget`, `--format`, `--output`, `--no-cache`, `--backend`, and `--tokenizer`.
- Python API: `ctxforge.api.Forge` with `pack`, `repo_map`, `explain`, `rank`, and `stats`.
- MCP server over stdio (`ctxforge mcp --root PATH`), JSON-RPC 2.0 with no extra dependencies, supporting protocol versions 2025-06-18, 2025-03-26, and 2024-11-05. Tools: `pack_context`, `repo_map`, `explain_selection`, and `index_stats`. Paths cannot leave `--root`, including through symlinks.

### Not yet included

- PyPI publication.
