# MCP server

ctxforge includes a Model Context Protocol server over stdio. An MCP client (Claude Code, Claude Desktop, Cursor, or another) starts it as a subprocess and calls its tools to get packed context, a repository map, ranking explanations, symbol lookups, and package lists. The server is part of the core package and adds no dependencies.

Start it with:

```bash
ctxforge mcp --root /path/to/repo
```

Options:

| Option | Default | Meaning |
|---|---|---|
| `--root PATH` | current directory | The repository the server may access. Every `path` argument must resolve inside it |
| `--live` | on | Keep a live index that a file watcher updates |
| `--no-live` | off | Re-scan on every tool call instead of watching files |

Protocol: JSON-RPC 2.0, one message per line on stdin and stdout. Diagnostics go to stderr. Supported protocol versions are `2025-06-18`, `2025-03-26`, and `2024-11-05`. If a client asks for another version, the server answers with the latest one (`2025-06-18`).

## Tools

The list below is copied from the `tools/list` response of `ctxforge/mcp_server.py` (v0.2.0). Each tool's `inputSchema` sets `additionalProperties: false`, so unknown arguments are rejected. Descriptions are the ones the server sends to the client. Parameters not marked as required have the default shown.

Shared parameter definitions used by several tools:

- `path`: repository directory. Relative paths are resolved against the server root. The resolved path must be inside the server root. Omit to use the server root.
- `query`: natural-language task, question, or keywords. Drives relevance ranking.
- `files`: array of repo-relative paths of files already being worked on.
- `diff`: `"git"` (working tree against HEAD, or against `git_rev`) or the text of a unified diff.
- `semantic`: `auto` (default), `off`, `builtin`, or `external`.
- `package`: monorepo only. Restrict results to this package (name or directory, see `list_packages`) and its direct internal dependencies.

### pack_context

> Build the most relevant code context for a task from a repository, fitted exactly into a token budget. Ranks symbols by query relevance and code-graph proximity to the given files/diff, including full bodies for the best matches and signatures only for the rest. Call this first when you need to understand unfamiliar code before editing it. Returns the packed context as text plus structured statistics.

| Parameter | Type | Required | Default | Description |
|---|---|---|---|---|
| `path` | string | no | server root | Repository directory to analyse. Relative paths are resolved against the server root. Must be inside the server root. Omit to use the server root. |
| `query` | string | no | | Natural-language task, question or keywords describing what you need context for (e.g. 'where is the retry logic for HTTP requests'). Drives relevance ranking. |
| `files` | array of string | no | | Repo-relative paths of files you are already working on; their neighbours (imports, callers) are ranked higher. |
| `diff` | string | no | | Either the literal string 'git' (use the working-tree git diff against HEAD, or against git_rev if given) or the text of a unified diff. Changed code and its dependencies are prioritised. |
| `semantic` | string, enum `auto`, `off`, `builtin`, `external` | no | | Semantic search mode: 'auto' (default; offline built-in embedding plus code-synonym expansion), 'off' (lexical only), 'builtin', or 'external' (fastembed / sentence-transformers if installed). |
| `package` | string | no | | Monorepo only: restrict results to this package (name or directory, see list_packages) and its direct internal dependencies. |
| `git_rev` | string | no | | Git revision to diff the working tree against (e.g. 'HEAD~3', 'main'). Implies diff='git' when diff is not given. |
| `budget` | integer, minimum 1 | no | `8000` | Maximum number of tokens in the returned context (hard limit). |
| `format` | string, enum `markdown`, `xml`, `json` | no | `markdown` | Output format of the packed context. |

Returns the packed context as text. `structuredContent` contains `root`, `format`, `tokens`, `budget`, `usage_ratio`, `candidates`, `selected`, `dropped`, `resolutions`, `files_indexed`, and `trace_id` when tracing is on.

### repo_map

> Get a compact, query-independent map of a repository: the globally most important files and symbols as signatures only (no bodies), ranked by code-graph centrality. Use it to orient yourself in a new codebase before asking for detailed context with pack_context.

| Parameter | Type | Required | Default | Description |
|---|---|---|---|---|
| `path` | string | no | server root | Repository directory to analyse. Relative paths are resolved against the server root. Must be inside the server root. Omit to use the server root. |
| `budget` | integer, minimum 1 | no | `2000` | Maximum number of tokens in the returned context (hard limit). |
| `package` | string | no | | Monorepo only: restrict results to this package (name or directory, see list_packages) and its direct internal dependencies. |

### explain_selection

> Explain why pack_context would select or skip items: returns a ranking table of the top candidate files/symbols with score, chosen resolution (full / signature / name / - for not selected), token cost and the reasons behind the score. Takes the same selectors as pack_context. Use it to debug or tune a query.

| Parameter | Type | Required | Default | Description |
|---|---|---|---|---|
| `path` | string | no | server root | Repository directory to analyse. Relative paths are resolved against the server root. Must be inside the server root. Omit to use the server root. |
| `query` | string | no | | Natural-language task, question or keywords describing what you need context for (e.g. 'where is the retry logic for HTTP requests'). Drives relevance ranking. |
| `files` | array of string | no | | Repo-relative paths of files you are already working on; their neighbours (imports, callers) are ranked higher. |
| `diff` | string | no | | Either the literal string 'git' (use the working-tree git diff against HEAD, or against git_rev if given) or the text of a unified diff. Changed code and its dependencies are prioritised. |
| `semantic` | string, enum `auto`, `off`, `builtin`, `external` | no | | Semantic search mode: 'auto' (default; offline built-in embedding plus code-synonym expansion), 'off' (lexical only), 'builtin', or 'external' (fastembed / sentence-transformers if installed). |
| `package` | string | no | | Monorepo only: restrict results to this package (name or directory, see list_packages) and its direct internal dependencies. |
| `budget` | integer, minimum 1 | no | `8000` | Maximum number of tokens in the returned context (hard limit). |
| `top` | integer, minimum 1 | no | `30` | Number of ranked rows to return. |

Returns a Markdown table (Rank, Score, Resolution, Tokens, Key, Reasons). `structuredContent.rows` holds the same rows as JSON.

### index_stats

> Return index statistics for a repository: file and symbol counts, languages, parser backend, tokenizer, cache usage and the most central symbols. Cheap way to check that a repository is indexed correctly.

| Parameter | Type | Required | Default | Description |
|---|---|---|---|---|
| `path` | string | no | server root | Repository directory to analyse. Relative paths are resolved against the server root. Must be inside the server root. Omit to use the server root. |

Returns the statistics as JSON text and as `structuredContent`.

### find_symbol

> Fast symbol lookup: find functions, classes and other definitions by name (exact, prefix, substring, camelCase/snake_case parts) or by a natural-language description (semantic matching, e.g. 'sign in user' also finds authenticate_user). Returns file, line range, kind and signature without bodies. Use it to locate a definition before asking pack_context for details.

| Parameter | Type | Required | Default | Description |
|---|---|---|---|---|
| `path` | string | no | server root | Repository directory to analyse. Relative paths are resolved against the server root. Must be inside the server root. Omit to use the server root. |
| `name` | string | no | | Symbol name or part of it (e.g. 'parse_config', 'ConfigParser.load'). |
| `query` | string | no | | Natural-language description of the symbol you look for. |
| `kind` | string | no | | Only this kind: function, class, method, interface, struct, enum, const, type or module. |
| `limit` | integer, 1 to 200 | no | `20` | Maximum number of results. |
| `semantic` | string, enum `auto`, `off`, `builtin`, `external` | no | | Semantic search mode: 'auto' (default; offline built-in embedding plus code-synonym expansion), 'off' (lexical only), 'builtin', or 'external' (fastembed / sentence-transformers if installed). |
| `package` | string | no | | Monorepo only: restrict results to this package (name or directory, see list_packages) and its direct internal dependencies. |

Give `name`, `query`, or both. The server returns an error if neither is given.

### list_packages

> List the packages detected in a monorepo (npm, Python, Go, Cargo, Maven/Gradle, .NET, ...) with their directories, file counts and internal dependencies. Use the names with the 'package' parameter of the other tools.

| Parameter | Type | Required | Default | Description |
|---|---|---|---|---|
| `path` | string | no | server root | Repository directory to analyse. Relative paths are resolved against the server root. Must be inside the server root. Omit to use the server root. |

### trace_recent

Listed only when tracing is enabled (`CTXFORGE_TRACE=1` in the server's environment). Without it the tool is not advertised.

> List the most recent context packs recorded by ctxforge (query, token usage, selected items), newest first. Only available when tracing is enabled (CTXFORGE_TRACE=1). Pass 'id' to see one trace in full including reasons and top dropped candidates.

| Parameter | Type | Required | Default | Description |
|---|---|---|---|---|
| `path` | string | no | server root | Repository directory to analyse. Relative paths are resolved against the server root. Must be inside the server root. Omit to use the server root. |
| `limit` | integer, 1 to 100 | no | `10` | Number of traces. |
| `id` | string | no | | Trace id (or unique prefix) to show in full. |

Trace records hold the query text and file paths of past packs, so this tool can expose what an earlier session asked for. See [ARCHITECTURE.md](ARCHITECTURE.md#context-traces-oz-015).

## Typical workflow

1. `repo_map` with a small budget, to see the layout and the central symbols.
2. `find_symbol` when the agent knows a name or a description of a definition.
3. `pack_context` with the task as `query`, and `files` if the agent already knows them.
4. `pack_context` with `diff: "git"` when reviewing a change, so the changed symbols seed the ranking.
5. `explain_selection` when the pack misses something, to see the scores and reasons.

## Client configuration

Before configuring a client, check that `ctxforge` runs from the same environment the client will use: `ctxforge --version`. If the client cannot find the command, use the full path to the executable, or `python -m ctxforge` with the interpreter that has ctxforge installed.

### Claude Code

Command line:

```bash
claude mcp add ctxforge -- ctxforge mcp --root /path/to/repo
```

Or a project file `.mcp.json` in the repository root:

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

### Claude Desktop

Add the server to `claude_desktop_config.json` and restart the app:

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

On Windows, Claude Desktop may not see the `PATH` you use in a terminal. If the server does not start, replace `"command"` with the full path to `ctxforge.exe`, or use:

```json
{
  "mcpServers": {
    "ctxforge": {
      "command": "py",
      "args": ["-m", "ctxforge", "mcp", "--root", "C:\\path\\to\\repo"]
    }
  }
}
```

### Cursor

Add the same block to `.cursor/mcp.json` in the project, or to the global Cursor MCP settings file:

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

### Keeping the index warm

By default the server keeps a live index with a file watcher. To run the watcher and the server in one process so both share the index, use `ctxforge watch --serve-mcp` in place of `ctxforge mcp`. The watcher is also useful on its own to see which files changed.

```bash
ctxforge watch /path/to/repo --serve-mcp
```

Note that `watch --serve-mcp` writes its change reports to stderr, so they do not reach the client.

## Security boundary

- `--root` is the only directory the server reads. Each `path` argument is resolved against it with `realpath`, and a resolved path outside the root is rejected with a tool error. Symlinks that point outside the root are therefore rejected too.
- The server does not open network connections and does not run the repository's code. It parses source files as text.
- Anything inside `--root` is readable to the client. `pack_context` returns source text, and the client (and the model behind it) sees it. Point `--root` only at code you want the agent to read. Use `.ctxignore` to keep secrets, fixtures, or generated files out of packs.
- The server writes to `<root>/.ctxforge/` (the index cache, embedding files, and traces when tracing is on). It does not modify source files.
- Traces are off by default. When on, they store query text, file paths, keys, and scores, but never source text. `trace_recent` returns them, so enable tracing only where that is acceptable.
- Protocol messages go to stdout only. Anything a client sees on stdout that is not JSON-RPC will break the session, so keep wrapper scripts quiet on stdout.
