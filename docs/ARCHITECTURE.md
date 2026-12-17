# ctxforge architecture

This document describes how ctxforge turns a repository and a task into a token-bounded context pack as of v0.2.0. It covers the module boundaries, the data model, the index and graph, the ranking formula (lexical, semantic, and structural signals), the packing algorithm, the budget guarantee loop, and the side modules for watch mode, traces, monorepo packages, bundles, and benchmarks.

## Pipeline

```mermaid
flowchart LR
    S[scanner.scan<br/>.gitignore, .ctxignore] --> P[parser<br/>symbols, refs, imports<br/>qualified refs, inherits]
    P --> G[graph.build_graph<br/>weighted directed graph]
    P --> E[embed<br/>PPMI+SVD or random indexing<br/>optional external model]
    L[lexicon<br/>code synonyms] --> R
    G --> R[rank<br/>BM25 + PPR + semantic + structural]
    E --> R
    K[packages<br/>monorepo boundaries] --> R
    R --> C[rank.to_candidates<br/>NAME / SIGNATURE / FULL costs]
    C --> Pk[packer<br/>multiple-choice knapsack]
    Pk --> Rd[render<br/>markdown, xml, json]
    Rd --> F[api.Forge<br/>budget guarantee loop]
    C -. incremental .-> D[(.ctxforge/index.sqlite)]
    W[watch.LiveIndex] -. keeps warm .-> F
    F -. opt-in .-> T[(.ctxforge/traces)]
```

The same steps as a list of calls:

```
scanner.scan()            -> list[SourceFile]
parser.parse_file_raw()   -> FileIndex per file (symbols, references, unresolved imports, inherit edges)
parser.resolve_imports()  -> import edges resolved against the full file list
parser.resolve_references -> qualified references resolved (self./this., aliases, module.fn, receiver hints)
graph.build_graph()       -> RepoGraph (weighted, directed; forward and reverse adjacency)
embed.load_or_fit()       -> built-in embedding model (or external embedder), cached on disk
rank.rank()               -> list[RankedItem]   (score + reasons)
rank.to_candidates()      -> list[Candidate]    (per-resolution text and token cost)
packer.pack()             -> PackResult         (chosen (Candidate, Resolution) pairs)
render.render()           -> str                (markdown, xml, or json)
api.Forge                 -> orchestrates the steps above, owns the live index, and enforces the budget
cli.main()                -> argparse front end over Forge
```

`ctxforge/api.py` is the only module that knows the whole pipeline. Most other modules are pure functions of their inputs. The exceptions are I/O modules: `scanner` (filesystem reads), `cache` (SQLite), `embed` (model files under `.ctxforge/`), `watch` (directory snapshots and a thread), `trace` and `bundle` (files under `.ctxforge/` or the bundle path), and `rank.git_diff` (a `git` subprocess).

## Modules

| Module | Responsibility | Notes |
|---|---|---|
| `models.py` | Shared data contract | Pure dataclasses, no I/O except `SourceFile.read_text()` |
| `scanner.py` | File discovery | gitignore-style matching with nested `.gitignore` and `.ctxignore`; built-in excludes; binary detection; 512 KB default size cap; symlinked directories are not followed |
| `parser.py` | Symbols, references, imports | tree-sitter and regex backends produce the same `FileIndex`; broken files produce an empty index rather than an exception; languages: Python, JS, TS, TSX, Go, Rust, Java, C#, PHP, Kotlin, Swift, C, C++, Ruby |
| `lexicon.py` | Code synonym lexicon | Hand-compiled groups such as `login / signin / authenticate / auth`; multi-word members match word sequences; used only for query expansion |
| `embed.py` | Semantic vectors | Built-in model learned from the repository (no network); optional external model through `[embed]` |
| `graph.py` | Symbol graph | Edge weights are module constants, overridable through `GraphWeights`; qualified and resolved references get their own weights |
| `rank.py` | Relevance | Tokenizer, BM25, personalized PageRank, semantic and synonym channels, seed construction, unified-diff parsing, package boost, `RankConfig` |
| `packages.py` | Monorepo structure | Detects packages from manifests (package.json, pyproject, setup.py/cfg, go.mod, Cargo.toml, pom.xml, Gradle, *.csproj, composer.json, Gemfile, Package.swift); builds a package dependency graph; pure stdlib |
| `packer.py` | Budget allocation | Multiple-choice knapsack with convex hull greedy, local search, and an exact DP used as a test oracle |
| `tokens.py` | Token counting | `auto`, `approx`, `cl100k_base`, `o200k_base`; explicit encodings raise if not cached locally |
| `cache.py` | Incremental index | SQLite store under `<root>/.ctxforge/index.sqlite`, schema version 2 |
| `watch.py` | Live index | `Watcher` (polling by default, optional `watchdog` wake-ups), `LiveIndex` keeps a `RepoIndex` current |
| `trace.py` | Context traces | Append-only JSONL records of each pack, opt-in; keys, scores, reasons, budget figures and the query text; never source text |
| `bundle.py` | Shareable index | `.ctxbundle` export and import, SHA-256 checked, no code execution on import |
| `bench.py` | Retrieval benchmark | Recall@k, MRR, nDCG@10, budget recall, latency; ablation over rankers |
| `render.py` | Output formats | `markdown`, `xml`, `json`; pure function over `RenderItem` |
| `api.py` | Orchestration | `Forge.pack`, `Forge.repo_map`, `Forge.explain`, `Forge.rank`, `Forge.packages`, `Forge.stats`, `Forge.close`; `live`, `semantic`, `trace` options |
| `cli.py` | Command line | `pack`, `map`, `explain`, `stats`, `mcp`, `watch`, `bench`, `trace`, `index`, `packages`; exit codes 0, 1, 2 |
| `mcp_server.py` | MCP stdio server | JSON-RPC 2.0 loop, seven tools (`trace_recent` only when tracing is on), path confinement to `--root` |

## Data model

All modules share the types in `models.py`. The conventions are fixed: paths are repository-relative with POSIX separators; line numbers are 1-based and inclusive; symbol IDs are `<path>::<qualname>`, with `#2`, `#3` suffixes for duplicate qualnames in one file.

- `SourceFile`: path, absolute path, language, size, mtime, SHA-1.
- `Symbol`: id, name, qualname, kind, path, start and end line, signature (header only), docstring first line, parent symbol id.
- `Reference`: source symbol (or `None` at module level), referenced name, kind (`call`, `import`, or `name`), and an optional qualifier (for `self.x`, `alias.fn`, or a receiver with a type hint).
- `ImportEdge`: raw target text, resolved repository path or `None` for external modules.
- `FileIndex` and `RepoIndex`: per-file and whole-repository aggregates. v0.2 adds inheritance edges (`inherit_edges`) and a `refs_resolved` flag.
- `Resolution`: an integer enum, `NAME` (0) < `SIGNATURE` (1) < `FULL` (2). Larger means more detail and more tokens.
- `Candidate`: one symbol or one whole file, with `score`, `reasons`, per-resolution `texts` and `costs`, and optional containment links (`parent_key`, `children`).
- `PackResult`: chosen `(Candidate, Resolution)` pairs in render order, `used_tokens`, `dropped`, and a `stats` dictionary.

## Index, references, and graph

### Qualified reference resolution (OZ-011)

Before a reference becomes a graph edge, the parser tries to bind it to one definition:

- `self.` and `this.` calls resolve to a method of the enclosing class.
- Import aliases (`import x as y`, `from m import f as g`) resolve to the original definition.
- `module.function` resolves through the resolved import of `module`.
- Receiver type hints (for example a parameter or variable annotated with a class) resolve `obj.method` to that class's method.

A reference that resolves to a definite symbol is weighted by `resolved_boost = 1.5`. A qualified reference that does not resolve falls back to a name match and is weighted by `qualified_guess = 0.7`. Calls to common builtin method names (`append`, `get`, and similar) are halved again, because they rarely mean a repository symbol. Repeated references to the same target add a sublinear multiplier, capped at 3.0.

### Graph edges

Default weights in `graph.py`:

| Edge | Weight | Meaning |
|---|---|---|
| `contains` | 0.5 | file to symbol it defines |
| `member` | 1.0 | method to enclosing class |
| `imports` | 0.8 | file to resolved import |
| `references` (call) | 1.0 | symbol to definition of a called name |
| `references` (name) | 0.4 | symbol to definition of a non-call name |
| `references` (import) | 0.6 | symbol to definition of an imported name |
| `inherits` (class) | 0.8 | subclass to base class |
| `inherits` (method) | 0.6 | overriding method to the overridden method |

Resolved references are multiplied by `resolved_boost` and unresolved qualified guesses by `qualified_guess`, as described above. Only `references` and `imports` edges count toward the structural importance term.

## Semantic search (OZ-010)

### Built-in model

The default `semantic="auto"` mode needs no network and learns from the repository itself:

1. Each symbol and file is a "document": name terms (weight 3), signature and docstring terms (weight 2), and body identifiers (weight 1, sublinear).
2. Term-term co-occurrence is counted within the same symbol and in a sliding window of 3 over the head terms.
3. The matrix is converted to positive PMI.
4. With numpy present (installed by the `[fast]` or `[embed]` extra), a deterministic randomized truncated SVD gives 128-dimensional term vectors (vocabulary capped at 3000). Without numpy, a pure-Python random-indexing fallback with a fixed seed gives the same kind of vectors. `backend_name()` reports which one is in use.
5. A document vector is the tf-idf weighted mean of its term vectors, L2-normalized. The query is embedded the same way.

The fitted model is kept in memory and persisted as `<root>/.ctxforge/embed-<backend>-<hash>.npz` or `.json`, outside the SQLite cache. The hash covers the (path, SHA-1) pairs and the model parameters, so any change to the indexed files refits the model.

### External model

`semantic="external"` (or `"builtin"` when no external model loads) uses `fastembed` (ONNX, CPU or CUDA when available; extra `[embed]`) or `sentence-transformers` (extra `[embed-st]`). The default model name is `BAAI/bge-small-en-v1.5`, set with `embed_model` or `--embed-model`. If neither package or no model file is available locally, the loader returns `None` and ctxforge uses the built-in model. Nothing is downloaded by ctxforge itself.

### Lexicon query expansion

Query words are stemmed and looked up in `lexicon.py`. A query word expands to its group members at weight `synonym_weight = 0.5`, but only if the word appears in at most 4% of symbols (`synonym_max_df`), so common words are not expanded. The expansion feeds a separate BM25 channel with gain `synonym_gain = 0.15`, capped at 0.5 times the best direct BM25 score.

### Semantic signal

Cosine similarities below `sem_min = 0.2` are ignored. The rest are scaled by their maximum, and the whole channel is multiplied by a confidence factor:

- `min(1, best_cosine / 0.35)`, so a weak best match counts for less.
- For the built-in model only, `min(1, nodes / 150)`, so a model fitted on a small repository fades in.

The top 10 semantic hits seed personalized PageRank with total mass `0.5`. External models skip the size fade.

## Ranking

### Tokenization

`rank.tokenize` splits camelCase, PascalCase, snake_case, kebab-case, and digit boundaries, lowercases, removes stopwords and single letters, and applies light suffix stemming. The same tokenizer is used for the query and for the index.

### BM25

Each symbol and file is a document. Parameters are `k1 = 1.2` and `b = 0.75`. Scores are normalized to `[0, 1]` by dividing by the maximum before they enter the final formula.

### Seeds and personalized PageRank

Seeds are built from four sources and then used as the personalization vector of a PageRank walk:

- Query: the top 30 BM25 hits, weighted by score, with total mass `query_mass = 1.0`.
- Semantic: the top 10 semantic hits, with total mass `sem_seed_mass = 0.5`.
- Files (`--files`): equal shares of `files_mass = 1.0`.
- Diff (`--diff`, `--diff-file`): total mass `diff_mass = 2.0`, split between changed files (weight 1) and changed symbols (weight 3). A symbol covering changed lines is a strong seed. An ancestor of another changed symbol is a weaker seed at 0.25 of that weight.

The walk uses damping `0.85`. The transition matrix is the forward graph plus `reverse_factor = 0.5` times the reversed edges, so relevance also flows to callers. Dangling nodes redistribute their mass through the personalization vector. `ppr_mode = "legacy"` (the default) uses the normalized PageRank as is.

### Structural importance

A global PageRank with no seeds gives `PR_global`. Structural importance is `structural(n) = 0.7 * PR_global_norm(n) + 0.3 * indegree_norm(n)`.

### Final score

For every node `n`, the score is:

```
final(n) = (alpha / F) * PPR_norm(n) + beta * BM25_norm(n) + delta * SEM_norm(n)
         + synonym_gain * SYN_norm(n) + (gamma / F) * structural(n) + bonus(n)
```

- `alpha = 0.50`, `beta = 0.35`, `delta = 0.40`, `gamma = 0.15`.
- `F` is `query_focus = 20` when the request has a query or semantic seeds and nothing else (no `--files`, no diff). Otherwise `F = 1`. In query-only mode, PageRank and structure are scaled down so that the directly matching symbols outrank their neighbours.
- `bonus(n)` adds `files_bonus = 0.15` for `--files` seeds, `diff_file_bonus = 0.10` for changed files, and `0.35 * w` for changed symbols, where `w` is `1.0` for a symbol that covers changed lines and `0.25` for an ancestor of one.
- Monorepo: when the repository has more than one detected package and seeds exist, every node in a seed's package is multiplied by `same_package_boost = 1.25`. `--package NAME` keeps only that package and its direct internal dependencies.
- With no seeds at all (for example `ctxforge map`), `final(n) = structural(n)`.

Adaptive fusion: when one of the top 5 direct BM25 candidates already covers most of the query terms (idf-weighted) or its name, the semantic and synonym weights are reduced automatically. The `delta`, `synonym_gain`, synonym cap and `sem_seed_mass` terms are each multiplied by `1 - confidence`, where confidence is a smoothstep over coverage (0.60 to 0.75 for terms, 0.35 to 0.50 for name coverage). It is disabled when `--files` or a diff is given, because the query is then secondary. `RankConfig.adaptive=False` restores the fixed weights.

Each ranked item carries reasons: the BM25 match, the semantic match with its cosine and the stem it came from, the seed that produced it, call-graph relations to seeds, the same-package boost, or PageRank spread. `ctxforge explain` prints the first two reasons per row.

## Packing

### Values and costs

A candidate `c` at resolution `r` has value `max(0, score(c)) * w[r]` with `w = {NAME: 0.15, SIGNATURE: 0.5, FULL: 1.0}`. Its cost is `costs[r] + overhead_per_item`, where the overhead is an estimate of the per-item wrapper cost in the chosen output format.

### Algorithm

1. For each candidate, build the upper convex hull of its `(cost, value)` options, starting from "omitted".
2. Sort all hull steps across all candidates by decreasing incremental efficiency `dv / dc`. Apply them in that order while they fit. A step that does not fit is skipped, and smaller later steps may still fit. This is the LP-relaxation greedy for the multiple-choice knapsack.
3. Run a second greedy that orders all options by absolute efficiency and takes the best one per candidate that still fits. Keep whichever start yields more value.
4. Local search with the leftover budget:
   - Single moves to any resolution, including non-hull jumps such as `NAME` to `FULL`, when they improve value and fit.
   - Pairwise swaps: raise one candidate while lowering or dropping a cheaper-value one.
5. Containment: if a candidate's container is packed at `FULL`, the contained candidate costs nothing, adds no value, and is reported as dropped.

`pack` is deterministic: ties break on candidate key. `pack_exact` is a tree-structured dynamic program that gives the true optimum on small instances. The test suite uses it as a reference for the heuristic.

## Budget guarantee loop

`Forge._pack_candidates` does not trust the packer's internal cost model alone. It runs the loop below:

1. Render an empty header and count it. If it alone exceeds the budget, return empty output with `header_exceeds_budget` set.
2. Estimate `overhead_per_item` by rendering two probe items and measuring the marginal cost.
3. Calibrate: up to three greedy passes adjust the overhead to the measured render.
4. Repack and render the result with up to six overhead adjustments. Keep the best render that fits. Stop as soon as the render is within 95% of the budget or the adjustment stops changing.
5. If nothing fits, retry with header slack: up to 24 attempts, each adding the measured excess to `slack`.
6. If still over budget, drop the lowest-scoring items one at a time until the output fits. As a last resort, return the header alone.

The result always satisfies `count(text) <= budget` for the counter in use. `PackResult.used_tokens`, `stats["render_slack"]`, and `stats["packer_used_tokens"]` record what happened.

`repo_map` uses the same loop with FULL resolution removed from every candidate, so it can only produce signatures and names.

## Token counting

`tokens.get_tokenizer("auto")` returns a tiktoken counter only when tiktoken is installed and its encoding file is already present in the cache directory named by `TIKTOKEN_CACHE_DIR` (or `DATA_GYM_CACHE_DIR`, or the system temp directory). It never downloads. Otherwise it returns an approximate regex counter calibrated to cl100k_base that errs high. The choice is memoized per process; `reset_auto_tokenizer()` clears it for tests.

## Index cache

File: `<root>/.ctxforge/index.sqlite`. The directory writes its own `.gitignore` containing `*`. The cache is created, rebuilt, or deleted only inside that directory.

Schema (version `2`):

```sql
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
-- rows: schema_version ("2"), ctxforge_version, backend
CREATE TABLE files(
    path TEXT PRIMARY KEY, sha1 TEXT NOT NULL, mtime REAL NOT NULL,
    size INTEGER NOT NULL, language TEXT, parsed_at REAL NOT NULL);
CREATE TABLE payload(path TEXT PRIMARY KEY, data TEXT NOT NULL);
-- payload.data is JSON: {"fi": <FileIndex>, "raw": <unresolved imports>}
```

Lookup per scanned file:

1. Hit if the stored size equals the scanned size and either the stored mtime equals the scanned mtime, or the stored SHA-1 equals the scanned SHA-1. On a SHA-1 hit with a different mtime, the stored mtime is refreshed.
2. Miss otherwise. The file is parsed and its payload rewritten in one transaction.
3. Files that disappeared are deleted from both tables.
4. Import and reference resolution are always re-run over the whole file set, because adding or removing one file can change how other files' references resolve. Raw imports are cached per file to make this possible.

On open, the database runs `PRAGMA quick_check`. If the check fails, or if `meta` does not match the current schema version, ctxforge version, and backend, the database is removed and rebuilt, and the `rebuilt` flag is set. Version 0.1.x caches therefore rebuild automatically. `Forge` falls back to an uncached build if the cache cannot be used at all.

## Live index and watch mode (OZ-013)

`watch.Watcher` detects changes without third-party packages: it takes directory snapshots (`os.scandir`, mtime and size, honouring the scanner's ignore rules) every `--interval` seconds (default 0.5) and batches changes until they have been quiet for `--debounce` seconds (default 0.3). If `watchdog` is installed it is used only to wake the poller early; the change set is always computed by the same snapshot diff, so both backends behave the same.

`watch.LiveIndex` keeps a `RepoIndex` current with `cache.load_or_build`. Readers always get the last complete index. `Forge(live=True)` uses it, and `ctxforge mcp` enables it by default (`--no-live` re-scans on every tool call instead). `ctxforge watch --serve-mcp` runs the MCP server in the same process so both share one warm index.

## Context traces (OZ-015)

Tracing is opt-in: `CTXFORGE_TRACE=1`, the `--trace` flag, or `trace=True` in the API. Each pack appends one JSON line to `<root>/.ctxforge/traces/YYYY-MM-DD.jsonl` (UTC date). A record holds the trace id, timestamp, ctxforge version, source (`cli`, `mcp`, `api`, or `vscode`), the query text, file seeds, a diff summary, budget and used tokens, and for each item its key, resolution, token cost, score, and reasons. It also lists the top dropped candidates and the stats. Source code text is never written. Query text is written, so a trace file can reveal what was asked. The store uses a cross-process lock, and `trace prune` deletes old files.

`trace diff A B` compares two records. `trace why ID KEY` explains whether a key was selected or dropped, and at what rank.

## Monorepo packages (OZ-017)

`packages.detect_packages` assigns each file to its nearest enclosing package directory. Recognized manifests: `package.json` (npm workspaces), `pyproject.toml` and `setup.py`/`setup.cfg`, `go.mod`, `Cargo.toml`, `pom.xml`, `build.gradle(.kts)` with `settings.gradle`, `*.csproj`, `composer.json`, `Gemfile` and `*.gemspec`, and `Package.swift`. Internal dependencies (workspace, path, or replace references) form the package graph. A single-package repository is ranked exactly as before, because the package boost is inert below two packages.

`--package` (and the `package` argument in the API and MCP tools) takes one of three forms: a package name, `name@kind` (for example `ctxforge@npm` or `ctxforge@python`), or the package directory (for example `packages/ui`). `PackageMap.resolve_name` tries the exact name, then the directory, then `name@kind`. If a bare name matches more than one package, it raises `AmbiguousPackage` and the CLI lists the candidates, each with its kind and directory, and asks for `name@kind` or the directory instead. Unknown names are an error.

## Shareable index bundles (OZ-018)

`ctxforge index export OUT` writes a gzip-compressed JSON `.ctxbundle` with a manifest (format version, ctxforge version, backend, file count, file SHA-1s) and a `content_sha256` over the canonical JSON of the index. Paths are repository-relative. On read, the manifest must contain all required fields, and the content hash is checked. Import also applies these checks:

- Every path must be a safe relative path; absolute paths and `..` are rejected.
- The JSON nesting depth is capped at 64, and the uncompressed size at 512 MB.
- The file is parsed as plain JSON. Nothing in the bundle is executed.
- Only entries whose SHA-1 matches the local file are inserted into `<root>/.ctxforge/index.sqlite`.

`ctxforge index info BUNDLE` prints the manifest after the same structural checks, without importing.

Security: only import bundles from sources you trust. The integrity hash detects corruption, not a malicious author.

## Benchmark harness (OZ-012)

`bench.py` runs a JSONL case file (`repo`, `query`, optional `files`, `diff` or `diff_symbols`, `gold`, `budget`, `kind`) against one or more rankers. Metrics are recall@1, 5, 10, 20, MRR, nDCG@10 with binary relevance, budget recall (share of gold keys packed at SIGNATURE or FULL within the budget), and mean latency. Everything is deterministic. `--ablation` compares hybrid, BM25 only, PPR only, BM25 with structure, and structure only. `--validate` checks that every gold key exists in the index. Results are described in [BENCHMARKS.md](BENCHMARKS.md).

## MCP server

`mcp_server.py` serves `ctxforge mcp --root PATH` over stdio. It reads JSON-RPC 2.0 messages one per line, writes protocol messages to stdout only, and sends diagnostics to stderr. It negotiates one of the protocol versions 2025-06-18, 2025-03-26, or 2024-11-05, and falls back to the latest when the client asks for another version.

The server exposes `pack_context`, `repo_map`, `explain_selection`, `index_stats`, `find_symbol`, and `list_packages`, plus `trace_recent` when tracing is enabled. Each tool advertises an input schema with `additionalProperties: false`, and its handler runs the same `Forge` pipeline as the CLI, so ranking and the budget guarantee are unchanged. Every `path` argument is resolved against `--root`, and a resolved path outside the root is rejected, including through symlinks. Full tool and parameter reference: [MCP.md](MCP.md).

## Testing

Tests live in `tests/test_ozNNN_<area>.py`, one file per feature ID, plus `tests/test_qa001_regressions.py` for QA fixes. They use only the fixtures in `tests/fixtures/` (`minirepo`, `polyglot`, `rankrepo`) and temporary repositories created by `conftest.py`. The packer tests compare the heuristic against `pack_exact` on random small instances.
