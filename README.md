# ctxforge

Query-aware, token-budgeted context packer for LLMs: it ranks a codebase's symbols against your task and fills an exact token budget with the most useful code.

## What's new in 0.2

- **Semantic search** with an offline model learned from your repository, plus a code-synonym lexicon (`login` finds `authenticate`). Optional external models through the `[embed]` extra.
- **Better reference resolution**: `self.` and `this.` methods, import aliases, `module.function`, and receiver type hints. Inheritance and overrides are graph edges.
- **Monorepo support**: package detection for npm, Python, Go, Cargo, Maven/Gradle, .NET and more, a `--package` filter, and a ranking boost for the seeds' package.
- **Live index** (`ctxforge watch`, live MCP server by default), **opt-in traces** (`trace list|show|diff|why`), and **shareable index bundles** (`index export|import`).
- **Symbol extraction for seven more languages**: C#, PHP, Kotlin, Swift, C, C++, and Ruby. New MCP tools: `find_symbol`, `list_packages`, and `trace_recent`.
- **VS Code extension 0.2.0** with an explain table, and a retrieval **benchmark** (`ctxforge bench`).

Benchmark on 64 stdlib cases (hybrid ranker): MRR rises from 0.323 (v0.1) to 0.447 with adaptive fusion (0.433 without it, v0.2.0). Budget coverage is 0.836 (0.773 without adaptive fusion), but R@10 is 0.633, slightly below 0.641 in v0.2.0, and lexical MRR on the held-out half is below plain BM25. See [docs/BENCHMARKS.md](docs/BENCHMARKS.md) for the method and limits.

Documentation: [Architecture](docs/ARCHITECTURE.md) · [Benchmarks](docs/BENCHMARKS.md) · [VS Code extension](docs/VSCODE.md) · [MCP server](docs/MCP.md) · [Contributing](docs/CONTRIBUTING.md) · [Changelog](docs/CHANGELOG.md)

## Why

Feeding a whole repository to a model wastes budget, and a plain signature map does not know what you are asking about. ctxforge sits between the two:

| | Whole-repo dumpers | Signature maps | ctxforge |
|---|---|---|---|
| Ranks against your task | Typically no | Typically ranks by global importance | Yes: BM25 over the query plus personalized PageRank over the symbol graph, with optional diff and file seeds |
| Budget control | Typically none, or cut off mid-file | Typically by item count or approximate size | Output is counted with a tokenizer and is guaranteed to fit the budget |
| Detail levels | Full text only | Signatures only | Each item is kept as full body, signature, or name, chosen by value per token |
| Explains its choices | Typically no | Typically no | `explain` prints each candidate's score, resolution, token cost, and reasons |
| Dependencies | Varies | Varies | Core is dependency-free; tree-sitter and tiktoken are optional extras |

Use the whole-repo approach when the repository is small enough to fit. Use a signature map when you only need an overview. Use ctxforge when the repository is larger than your budget and you know the question.

## Install

```bash
pip install ctxforge
pip install "ctxforge[full]"   # adds tree-sitter parsing and exact tiktoken counts
pip install "ctxforge[fast]"   # adds numpy: SVD-based semantic model (otherwise random indexing)
pip install "ctxforge[embed]"  # optional external model via fastembed (ONNX)
```

The PyPI release is pending; until then, install from a clone:

```bash
git clone <this-repo> ctxforge && cd ctxforge
pip install -e .              # core, regex parser, approximate token counter
pip install -e ".[full]"      # tree-sitter parser and tiktoken
```

Requires Python 3.10 or newer.

## Quickstart

The examples below were run against a copy of this repository, so the `.ctxforge/` index cache is created in the copy and not in your tree. Run them the same way on your own project, or from a copy of it.

```bash
cp -r ctxforge /tmp/demo && cd /tmp/demo

ctxforge pack -q "pagerank seeds" -b 1000
```

Output (stdout is the packed context; the summary line goes to stderr):

````text
ctxforge: 972/1000 tokens (97.2%) | 12 selected of 300 candidates (full 3, signature 9, name 0) | 33 files indexed, cache: 0 hit / 33 miss | 0.83s
# ctxforge context

Query: pagerank seeds | Budget: 1000 tokens

## ctxforge/rank.py

### `pagerank` (lines 165-210, signature)
```python
def pagerank(adj: dict[str, dict[str, float]], personalization: Optional[dict[str, float]] = None,
             damping: float = 0.85, tol: float = 1e-9, max_iter: int = 100) -> PageRankResult:
    """Power iteration. Dangling nodes redistribute their mass via the"""
    …
```
````

Build a repository map with no query. It keeps signatures only and ranks by global importance:

```bash
ctxforge map -b 600
```

Explain why items were chosen, with scores and reasons:

```bash
ctxforge explain -q "bm25 tokenize" -b 1000 --top 5
```

```text
RANK    SCORE  RESOLUTION  TOKENS  KEY / REASONS
   1   0.8942  signature       68  ctxforge/rank.py::build_bm25_parts
                                     - BM25 match: 'bm 25 tokenize' (29.58)
                                     - semantic match (0.78): 25 ~ 'bm'
   2   0.8902  full            58  ctxforge/rank.py::build_bm25
                                     - BM25 match: 'bm 25' (25.59)
                                     - semantic match (0.90): 25 ~ 'bm'
```

The scores depend on the repository, so your numbers will differ. Use `-f json` to get every candidate, including the ones that were not selected.

Index statistics (add `--json` for machine-readable output):

```bash
ctxforge stats
```

Seed the ranking from your uncommitted changes. This needs a git repository:

```bash
ctxforge pack --diff -b 800          # working tree vs HEAD
ctxforge pack --diff main -b 800     # working tree vs a revision
ctxforge explain --diff -b 800       # same selectors work with explain
ctxforge pack --diff-file my.patch   # or read a unified diff ('-' for stdin)
ctxforge pack --files src/a.py -b 800
```

The `--diff` seeding from a real edit ranks the changed symbol first:

```text
   1   0.8918  signature      125  ctxforge/packer.py::pack
                                     - diff: lines 461 changed
   2   0.2705  name             7  ctxforge/packer.py
                                     - diff: lines 461 changed
```

Output formats: `-f markdown` (default), `-f xml`, `-f json`. Write to a file with `-o out.md`.

Run `ctxforge --help` or `ctxforge pack --help` for all options.

## Python API

```python
from ctxforge import Forge

forge = Forge("path/to/repo")
out = forge.pack(query="token budget knapsack", budget=4000, format="markdown")
print(out.text)
print(out.tokens, "<=", 4000)            # counted with the forge's tokenizer

for row in forge.explain(query="token budget knapsack", budget=4000, top=5):
    print(row.rank, row.key, row.resolution, row.tokens)
```

`Forge.pack`, `Forge.repo_map`, `Forge.explain`, `Forge.rank`, `Forge.packages`, and `Forge.stats` are the public methods.

New in 0.2:

```python
with Forge("path/to/repo", live=True, semantic="auto", trace=True) as forge:   # live index, tracing on
    out = forge.pack(query="sign in user", budget=4000, package="ui")         # monorepo filter: a name from `ctxforge packages`
    print(forge.last_trace_id)                                                # recorded in .ctxforge/traces
    data = forge.explain(query="sign in user", as_dict=True)                  # JSON-friendly; unselected rows have resolution None
```

`semantic` is `auto` (offline built-in embedding plus code synonyms), `off`, `builtin` or `external` (fastembed / sentence-transformers, with `embed_model`). `live=True` keeps the index fresh with a file watcher; call `close()` or use the context manager. `trace=None` follows `CTXFORGE_TRACE`.

## CLI reference (0.2)

| Command | Purpose |
|---|---|
| `pack`, `map`, `explain` | `--semantic {auto,off,builtin,external}`, `--embed-model NAME`, `--package NAME`, `--trace`; `explain -f json` prints every candidate (`resolution: null` = not selected) |
| `watch [PATH] [--serve-mcp]` | keep the index warm, report changes on stderr, optionally serve MCP from the same process |
| `bench CASES [--ablation] [--json OUT] [--md OUT] [--validate]` | retrieval benchmark (recall@k, MRR, nDCG, budget coverage) |
| `trace list\|show ID\|diff A B\|why ID KEY\|prune` | inspect recorded context packs (opt-in: `CTXFORGE_TRACE=1` or `--trace`; records keys, scores, reasons, budget figures and the query text, never source code) |
| `index export OUT \| import BUNDLE \| info BUNDLE` | share a prebuilt index (checksummed `.ctxbundle`) |
| `packages [PATH] [--json]` | detected monorepo packages and their dependency graph |
| `stats` | now also lists packages, resolved-reference ratio and embedding status |
| `mcp [--no-live]` | MCP server; the index is live by default |

`--package` accepts a package name (`ctxforge`), a name with its ecosystem (`ctxforge@npm`, `ctxforge@python`), or the package directory (`packages/ui`). If a bare name matches more than one package, the command fails and lists the candidates, for example `package name 'ctxforge' is ambiguous: ctxforge@npm (npm, dir 'js'), ctxforge@python (python, dir 'python'); use name@kind or the package directory`. Run `python -m ctxforge pack --help` for the flag reference.

**Security note for `index import`:** Only import bundles from sources you trust; integrity hash detects corruption, not a malicious author.

## Use with Claude Code / MCP

ctxforge includes a Model Context Protocol server over stdio. It speaks JSON-RPC 2.0, adds no dependencies beyond the core package, and supports protocol versions 2025-06-18, 2025-03-26, and 2024-11-05.

Start it with `--root` set to the repository the agent may read. The server does not let any `path` argument leave that root, including through symlinks. Without `--root` it uses the current directory.

```bash
ctxforge mcp --root /path/to/repo
```

Register it with Claude Code:

```bash
claude mcp add ctxforge -- ctxforge mcp --root /path/to/repo
```

Or add it to `.mcp.json` (Claude Code) or `claude_desktop_config.json` (Claude Desktop):

```json
{
  "mcpServers": {
    "ctxforge": {
      "command": "ctxforge",
      "args": ["mcp", "--root", "/path/to/repo"]
    }
  }
}
```

### Tools

| Tool | Arguments (defaults) | Result |
|---|---|---|
| `pack_context` | `path`, `query`, `files[]`, `diff` (`"git"` or unified diff text), `git_rev`, `budget` (8000), `format` (`markdown`, `xml`, `json`) | Packed context as text, plus `structuredContent` with `tokens`, `budget`, `usage_ratio`, `candidates`, `selected`, `dropped`, `resolutions`, `files_indexed` |
| `repo_map` | `path`, `budget` (2000) | Signatures only, ranked by global importance, with no query |
| `explain_selection` | `path`, `query`, `files[]`, `diff`, `budget` (8000), `top` (30) | Ranking table: score, resolution, token cost, and reasons for each candidate |
| `index_stats` | `path` | Index statistics: file and symbol counts, languages, backend, cache use, packages, embedding status |
| `find_symbol` | `path`, `name` or `query`, `kind`, `limit` (20), `semantic`, `package` | Fast symbol lookup by name (exact, prefix, substring, name parts) or by description (semantic) |
| `list_packages` | `path` | Monorepo packages with directories, file counts and internal dependencies |
| `trace_recent` | `path`, `limit` (10), `id` | Recent recorded packs; only listed when `CTXFORGE_TRACE=1` |

`pack_context`, `explain_selection` also accept `semantic` and `package`; `repo_map` accepts `package`. Packs made through MCP are recorded with source `mcp` when tracing is enabled.

`git_rev` is a revision to diff the working tree against. Giving it without `diff` implies `diff: "git"`.

The full parameter reference, the client configuration for Cursor and Claude Desktop, and the security boundary are in [docs/MCP.md](docs/MCP.md).

### Typical agent workflow

1. Call `repo_map` with a small budget to see the layout and the central symbols.
2. Call `pack_context` with the task as `query`, and `files` if the agent already knows them, to get the code the task needs.
3. When reviewing a change, call `pack_context` with `diff: "git"`. The changed symbols then seed the ranking.

## How it works

```mermaid
flowchart LR
    A[scan<br/>.gitignore, .ctxignore] --> B[parse<br/>tree-sitter or regex]
    B --> C[symbol graph<br/>files, symbols, references, imports]
    C --> D[rank<br/>BM25 + personalized PageRank]
    D --> E[multi-resolution knapsack<br/>NAME, SIGNATURE, FULL]
    E --> F[render<br/>markdown, xml, json]
    B -. incremental .-> G[(.ctxforge/index.sqlite)]
```

1. **Scan** walks the tree, honoring `.gitignore` and `.ctxignore`, skipping binaries, lock files, and files over 512 KB.
2. **Parse** extracts definitions, signatures, docstrings, line ranges, references, and imports. It uses tree-sitter when available and a regex fallback otherwise.
3. **Graph** links files, symbols, references, and resolved imports into one weighted directed graph.
4. **Rank** scores every symbol and file by a blend of query relevance (BM25), graph proximity to the seeds (personalized PageRank), and structural importance. See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the formula.
5. **Pack** chooses, for each candidate, one of three resolutions or none, to maximize total value within the budget.
6. **Render** emits the chosen items grouped by file, in line order.

## Budget guarantee

The packer runs a multiple-choice knapsack over (candidate, resolution) options, with local search afterwards. After rendering, the real output is counted again. If it is over budget, the packer reserves the excess as extra overhead and repacks. If that still fails, it drops the lowest-scoring items. The returned text is therefore always at or under the budget, as measured by the tokenizer in use. A budget too small for even the header produces empty output with a warning.

The `auto` tokenizer uses exact tiktoken counts only when the encoding is already in a local cache, and never downloads one. Otherwise it uses an approximate counter that is calibrated to cl100k_base and deliberately errs high. The guarantee holds for the counter ctxforge uses; a different model tokenizer may count differently, so leave some margin for it.

## Supported languages

| Language | Extensions | Symbols and references | Import resolution |
|---|---|---|---|
| Python | `.py`, `.pyi` | yes | yes |
| JavaScript | `.js`, `.mjs`, `.cjs`, `.jsx` | yes | yes |
| TypeScript | `.ts`, `.mts`, `.cts` | yes | yes |
| TSX | `.tsx` | yes | yes |
| Go | `.go` | yes | yes |
| Rust | `.rs` | yes | yes |
| Java | `.java` | yes | yes |
| C# | `.cs` | yes | yes |
| PHP | `.php` | yes | yes |
| Kotlin | `.kt`, `.kts` | yes | yes |
| Swift | `.swift` | yes | yes |
| C | `.c`, `.h` | yes | yes |
| C++ | `.cpp`, `.cc`, `.hpp`, ... | yes | yes |
| Ruby | `.rb` | yes | yes |

Other recognized files (Markdown, JSON, YAML, TOML) are packed as whole-file candidates and do not contribute to the symbol graph.

## Configuration

- **`.ctxignore`**: gitignore syntax, read from the repository root and any subdirectory, in addition to `.gitignore`. Use it to keep test fixtures or generated code out of a pack. This repository's own `.ctxignore` excludes `tests/fixtures/`.
- **`CTXFORGE_BACKEND`**: `regex` or `treesitter` forces a parser backend. The `--backend` flag overrides it.
- **`TIKTOKEN_CACHE_DIR`**: where tiktoken looks for its encoding files. The `--tokenizer` flag accepts `auto`, `approx`, `cl100k_base`, or `o200k_base`; an explicit encoding fails with a clear error if it is not cached.
- **`--semantic auto|off|builtin|external`** (default `auto`): `auto` uses the offline built-in model and synonyms; `off` is lexical only; `external` uses `--embed-model` (fastembed or sentence-transformers, only if installed and already downloaded).
- **`CTXFORGE_TRACE=1`**: record each pack in `.ctxforge/traces`. The traces hold query text, so enable them only where that is acceptable.
- **`--no-cache`**: skip reading and writing `.ctxforge/index.sqlite`. The cache is incremental, keyed by path, size, mtime, and SHA-1, and it ignores itself through its own `.gitignore`.

Exit codes: `0` success, `1` runtime error, `2` usage error.

## Roadmap

- PyPI release of the `0.2.x` line.

## Benchmarks

`ctxforge bench` measures retrieval quality on a JSONL case file. The shipped set has 64 cases built from CPython standard library packages (31 lexical, 22 semantic, 11 structural). With adaptive fusion, the hybrid ranker reaches MRR 0.447, R@10 0.633 and BudgetR 0.836. Lexical BudgetR is 0.935. Those numbers are for the full set; the tuning used only half of the cases, and on the other half lexical MRR (0.508) is slightly below plain BM25 (0.520). The set was written by hand and is small, so treat the figures as directional. Method, metrics, the full v0.1 to v0.2 tables, and how to run the benchmark on your own repository are in [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

```bash
ctxforge bench benchmarks/stdlib/cases.jsonl --ablation --md bench.md
```

## VS Code

The extension in `editors/vscode/` runs the CLI from VS Code: pack for a task, pack the diff or the selection, view the repo map, and explain selections. Install the packaged file with `code --install-extension editors/vscode/ctxforge-0.2.0.vsix`. Commands, settings, and Windows notes are in [docs/VSCODE.md](docs/VSCODE.md).

## Contributing

See [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md) for the development setup, test commands, the feature ID convention, and how to add a language. Design notes live in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Release history is in [docs/CHANGELOG.md](docs/CHANGELOG.md).

## License

Apache-2.0. See [LICENSE](LICENSE).
