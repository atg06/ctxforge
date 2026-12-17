# Benchmarks

ctxforge ships a retrieval benchmark (`ctxforge bench`, implemented in `ctxforge/bench.py`). It measures whether the symbols and files a developer needs appear high in the ranking, and whether they survive the token budget. This page describes the method, the dataset, the metrics, the v0.1 to v0.2 results, and the limits of those results.

## Method

For each case the harness:

1. Builds the index of the case's repository (for the shipped dataset, a temporary copy of selected CPython standard library packages).
2. Runs each ranker on the case's query, seed files, or synthetic diff, with the case's budget (default 4000 tokens).
3. Records the rank of the first ranked item that matches each gold key.
4. Packs the case under the budget and records which gold keys are carried at SIGNATURE or FULL resolution.

Everything is deterministic: the same code and the same dataset give the same numbers. Latency is the only machine-dependent figure.

### Rankers

| Ranker | What it uses |
|---|---|
| `hybrid` | Default. BM25, personalized PageRank, semantic channel, synonym channel, structural term |
| `bm25` | BM25 over the query only |
| `ppr` | Personalized PageRank only, seeded by the query and files |
| `bm25+struct` | BM25 plus the structural term |
| `struct` | Structural term only, with no query or seed |

`--ablation` runs the five rankers above. Without it, only `hybrid` runs.

## Dataset

`benchmarks/stdlib/cases.jsonl` with metadata in `benchmarks/stdlib/meta.json`.

- 64 cases, all on one repository spec: `stdlib:email,json,http,logging,argparse,csv,urllib,collections`. The harness copies those packages (tests excluded) from the running interpreter's standard library into a temporary directory, so no network access or vendored copy is needed. The reference interpreter is CPython 3.13.
- Kind distribution: 31 `lexical`, 22 `semantic`, 11 `structural`.
  - `lexical`: query words overlap identifiers or docstrings. Example: "parse a URL into scheme, netloc, path and query components", gold `urllib/parse.py::urlparse`.
  - `semantic`: the query is a paraphrase with little word overlap, so the synonym lexicon and the semantic channel are needed.
  - `structural`: the case gives seed files (8 cases) or a synthetic diff (3 cases), and the expected answers are graph neighbours of the seeds.
- 54 cases have a natural-language query and 10 do not (structural cases).
- Gold keys: 36 cases have one gold key and 28 have two. There are 85 symbol keys (`path::qualname`) and 7 file keys.
- Budget: 4000 tokens for every case. Gold match mode: `any` (a file key matches the file or any symbol in it).

Gold keys were chosen by reading the stdlib sources: the definition that implements the behaviour asked about, plus its direct collaborator where a question spans two definitions. Run `--validate` to check that every gold key exists in the index of the current interpreter. Some private symbols may differ between Python minor versions.

## Metrics

Metrics are macro-averaged over cases, so each case counts the same regardless of how many gold keys it has.

| Metric | Definition |
|---|---|
| `R@k` (recall@k) | For a case, the share of its gold keys whose first matching item ranks at or above `k`. Averaged over cases. |
| `MRR` | Reciprocal of the best (lowest) rank of any gold key, 0 if none ranks. Averaged over cases. |
| `nDCG@10` | Binary relevance: an item is relevant if it is the first match of a gold key. Ideal DCG places `min(|gold|, 10)` relevant items first. Never exceeds 1. |
| `BudgetR` | Share of gold keys carried by a packed item at SIGNATURE or FULL resolution within the case budget. A FULL container also carries the bodies of its children. |
| `ms/case` | Mean wall-clock time per case for the ranker (ranking and packing). Machine dependent. |

`R@1` is strict: the gold item must be the top result.

## Results: v0.1 to v0.2

Command used for the v0.2.0 numbers:

```bash
ctxforge bench benchmarks/stdlib/cases.jsonl --ablation --json bench.json --md bench.md
```

The v0.1 baseline is in `ofis/BENCH-BASELINE.md` (measured before the OZ-010 and OZ-011 changes). Both sets of numbers come from the same dataset and budget.

### Hybrid ranker (default), overall

| version | n | R@1 | R@5 | R@10 | R@20 | MRR | nDCG@10 | BudgetR | ms/case |
|---|---|---|---|---|---|---|---|---|---|
| v0.1 | 64 | 0.117 | 0.469 | 0.602 | 0.711 | 0.323 | 0.371 | 0.820 | 517.4 |
| v0.2 | 64 | 0.250 | 0.500 | 0.641 | 0.734 | 0.433 | 0.457 | 0.773 | 399.6 |
| change | | +0.133 | +0.031 | +0.039 | +0.023 | +0.110 | +0.086 | -0.047 | |

### Hybrid ranker by kind

| kind | version | n | R@1 | R@5 | R@10 | R@20 | MRR | nDCG@10 | BudgetR |
|---|---|---|---|---|---|---|---|---|---|
| lexical | v0.1 | 31 | 0.145 | 0.694 | 0.774 | 0.903 | 0.442 | 0.508 | 0.952 |
| lexical | v0.2 | 31 | 0.403 | 0.661 | 0.790 | 0.871 | 0.596 | 0.627 | 0.823 |
| semantic | v0.1 | 22 | 0.136 | 0.273 | 0.432 | 0.500 | 0.254 | 0.265 | 0.591 |
| semantic | v0.2 | 22 | 0.159 | 0.364 | 0.432 | 0.568 | 0.327 | 0.299 | 0.636 |
| structural | v0.1 | 11 | 0.000 | 0.227 | 0.455 | 0.591 | 0.126 | 0.197 | 0.909 |
| structural | v0.2 | 11 | 0.000 | 0.318 | 0.636 | 0.682 | 0.186 | 0.296 | 0.909 |

### All rankers, v0.2.0

| ranker | R@1 | R@5 | R@10 | R@20 | MRR | nDCG@10 | BudgetR |
|---|---|---|---|---|---|---|---|
| hybrid | 0.250 | 0.500 | 0.641 | 0.734 | 0.433 | 0.457 | 0.773 |
| bm25 | 0.266 | 0.453 | 0.531 | 0.594 | 0.402 | 0.412 | 0.672 |
| ppr | 0.117 | 0.359 | 0.562 | 0.727 | 0.300 | 0.336 | 0.672 |
| bm25+struct | 0.266 | 0.438 | 0.531 | 0.594 | 0.407 | 0.412 | 0.727 |
| struct | 0.078 | 0.234 | 0.359 | 0.523 | 0.217 | 0.222 | 0.430 |

### Where the hybrid ranker is weaker

- Lexical cases lose some budget coverage: BudgetR 0.952 to 0.823, R@5 0.694 to 0.661, R@20 0.903 to 0.871. On lexical cases alone, plain `bm25` still beats the hybrid on R@10 (0.839) and BudgetR (0.887). The adaptive fusion section below raises lexical BudgetR to 0.935 with this release's code, but on the held-out half lexical MRR is still slightly below BM25.
- Overall BudgetR fell from 0.820 to 0.773 in v0.2.0 (0.836 with adaptive fusion).
- The `struct` ranker is not a true lower bound any more: with the semantic default it returns non-zero results (R@20 0.523). This may be a measurement artefact, so do not read `struct` as a floor when comparing versions.

## Adaptive fusion (QA-002)

Adaptive fusion lowers the semantic and synonym weights when a direct BM25 or name match already covers the query (see [ARCHITECTURE.md](ARCHITECTURE.md#ranking)). The hybrid ranker was tuned on the half of the cases where `crc32(id) % 2 == 0` and checked on the other half. Budget is 4000. "Without" is the same code with `RankConfig.adaptive=False`.

Overall, hybrid ranker, 64 cases:

| variant | MRR | R@10 | R@20 | BudgetR |
|---|---|---|---|---|
| without adaptive fusion | 0.433 | 0.641 | 0.734 | 0.773 |
| with adaptive fusion | 0.447 | 0.633 | 0.742 | 0.836 |

By kind, all cases (31 lexical, 22 semantic; structural is not broken down in the QA-002 report):

| kind | MRR (without to with) | BudgetR (without to with) |
|---|---|---|
| lexical | 0.596 to 0.626 | 0.823 to 0.935 |
| semantic | 0.327 to 0.325 | 0.636 to 0.659 |

Plain BM25 with the same code reaches lexical MRR 0.625 and lexical BudgetR 0.919, so the hybrid's lexical MRR (0.626) is only just above it.

Limits of this result:

- Lexical MRR on the held-out half is 0.508 with adaptive fusion (0.501 without), below plain BM25 at 0.520. The lexical MRR gain comes from the tuning half. The hybrid is at or above BM25 only when both halves are combined.
- Semantic R@10 fell from 0.432 to 0.386 over all 22 cases. The drop comes from one case on the tuning half. The held-out half is unchanged.
- Overall R@10 fell from 0.641 to 0.633.
- Threshold choices are sensitive to boundary cases such as `lex-mutex-group` and `sem-path-to-url`. About 15 candidate configurations were tried.
- The `bm25` variant also includes the semantic term `delta`, so it changed slightly too (MRR 0.617 to 0.625 on lexical cases).

## Reproduce on your own repository

The benchmark format is generic. A case file is JSON Lines, one case per line:

```json
{"id": "my-001", "kind": "lexical", "repo": "/path/to/my/repo", "query": "where are retries configured", "gold": ["src/http/client.py::RetryPolicy"], "budget": 4000}
```

Field meanings:

- `id`: unique case id.
- `kind`: `lexical`, `semantic`, or `structural`. Used only for grouping in the report.
- `repo`: an absolute path, a path relative to the cases file, or `stdlib:<modules>`.
- `query`: optional natural-language question.
- `files`: optional seed files, repository-relative.
- `diff`: optional unified diff text, or `{path: [[start, end]]}`.
- `diff_symbols`: optional list of `path::qualname` keys. The harness turns them into a synthetic diff over the symbols' current line ranges.
- `gold`: keys that a developer would need. `path` for a file or `path::qualname` for a symbol.
- `budget`: optional token budget, default 4000.

Then:

```bash
# 1. make sure every gold key exists in the index
ctxforge bench my-cases.jsonl --validate

# 2. run the hybrid ranker, then all ablation rankers
ctxforge bench my-cases.jsonl --json my.json --md my.md
ctxforge bench my-cases.jsonl --ablation --md my-ablation.md

# 3. use exact file matching if file gold should not match symbols inside the file
ctxforge bench my-cases.jsonl --file-match exact
```

Write the gold keys by hand from the code, before you look at what ctxforge returns. Otherwise the numbers measure your tuning, not the ranker. Keep a held-out part of the set that you do not use while changing weights.

## Honest limitations

- One language and one code base. The shipped set is pure-Python standard library code: well named, heavily docstringed, and with few dynamic tricks. Results on Go, Rust, or a large application may differ, and the set says nothing about C++, C#, or the other languages in the parser.
- Gold keys were chosen by hand. The author read the sources and picked the definitions that answer each query. Some gold keys are a judgement call, and the set cannot show how often a reviewer would consider a different definition correct.
- In-sample numbers. The same set was available during v0.2 development and the ablation was used to choose what to improve, so the v0.2 figures are not a held-out estimate.
- Small set. 64 cases give wide confidence intervals; a change of 0.03 in R@5 is within noise for this size. Treat the differences as directional.
- Latency depends on the machine and on Python version. The v0.2 figures are from a single run on one machine and are not comparable across machines.
- The benchmark measures retrieval and packing for a single query. It does not measure whether the packed context helps an agent solve a task.

## Files

- `benchmarks/stdlib/cases.jsonl`: the 64 cases.
- `benchmarks/stdlib/meta.json`: dataset description, gold policy, and counts.
- `ofis/BENCH-v0.2.md`: the full v0.2.0 report, including per-kind tables.
- `ofis/BENCH-BASELINE.md`: the v0.1 baseline.
