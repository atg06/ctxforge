# VS Code extension

The ctxforge extension runs the ctxforge command line from inside VS Code. You can pack context for a task, pack the current diff or the selection, view the repository map, and explain why items were ranked as they were. The extension does not contain its own ranking code: it calls the installed `ctxforge` CLI and shows the result.

Version: 0.2.0. Source: `editors/vscode/` (TypeScript). The packaged file is `editors/vscode/ctxforge-0.2.0.vsix`.

## Requirements

- VS Code 1.85 or newer.
- Python 3.10 or newer, with ctxforge installed where VS Code can run it:

  ```bash
  pip install -e ".[full]"    # from a clone of the repository
  ```

  Without the `[full]` extra the regex parser and the approximate token counter are used. Both work.

## Install from the .vsix

From the repository root:

```bash
code --install-extension editors/vscode/ctxforge-0.2.0.vsix
```

Then reload the VS Code window. The extension activates on startup, and its output goes to the channel named `ctxforge`.

To build the package yourself:

```bash
cd editors/vscode
npm install
npm run compile      # TypeScript to out/
npm test             # compiles, then runs node --test on out/test/*.test.js
npm run package      # vsce package, writes ctxforge-<version>.vsix
```

## Commands

All commands are in the `ctxforge` category in the Command Palette (Ctrl+Shift+P, then type "ctxforge").

| Command | Title shown | What it does |
|---|---|---|
| `ctxforge.pack` | Pack Context for Task… | Asks for a task description and a budget, runs `pack` on the workspace, and sends the packed context to the chosen output |
| `ctxforge.packDiff` | Pack Current Diff | Runs `pack` seeded from the working-tree git diff. Needs a git repository |
| `ctxforge.packSelection` | Pack Selection/Current File | Packs the current file, using the selected text as the query when there is a selection. Also in the editor context menu |
| `ctxforge.repoMap` | Repo Map | Runs `map` with signatures only. The budget is the smaller of the setting and 4000 tokens |
| `ctxforge.explainSelection` | Explain Selection | Runs `explain` for the selected text, or asks for a query when nothing is selected. Also in the editor context menu when text is selected |

Results open in a webview table beside the editor (for explain and the repo map). Pack results go to the clipboard, the editor, or both, as set by `ctxforge.output`. In the explain table, rows that were not selected are greyed out. Clicking a row opens that file at its line, if the file is inside the workspace.

The status bar item shows the tokens used against the budget for the last pack.

## Settings

All settings are under `ctxforge.*` (File, Preferences, Settings, search "ctxforge").

| Setting | Default | Values | Purpose |
|---|---|---|---|
| `ctxforge.executable` | `ctxforge` | any command line | Command used to run ctxforge. Split on spaces, with no shell. Use double quotes for paths with spaces |
| `ctxforge.budget` | `8000` | number, minimum 100 | Token budget for packed context |
| `ctxforge.format` | `markdown` | `markdown`, `xml`, `json` | Output format of packed context |
| `ctxforge.output` | `clipboard` | `clipboard`, `editor`, `both` | Where packed context goes |
| `ctxforge.backend` | `default` | `default`, `regex`, `treesitter` | Parser backend. `default` lets the CLI choose |
| `ctxforge.semantic` | `auto` | `auto`, `off`, `builtin`, `external` | Semantic search mode, as in the CLI `--semantic` option |
| `ctxforge.package` | empty | package name or directory | Monorepo only: keep results to this package and its direct dependencies |

Example `settings.json`:

```json
{
  "ctxforge.executable": "python -m ctxforge",
  "ctxforge.budget": 6000,
  "ctxforge.output": "both",
  "ctxforge.semantic": "auto"
}
```

## Windows notes

- If the default `ctxforge` command is not on `PATH`, the extension tries `python -m ctxforge` and then `py -m ctxforge` automatically. This happens only when `ctxforge.executable` is still the default `ctxforge` (or a path that ends in `ctxforge`, `ctxforge.exe`, or `ctxforge.cmd`).
- If you use a virtual environment, either add its `Scripts` folder to `PATH` or set `ctxforge.executable` to the full path of `ctxforge.exe` in that environment, in double quotes if the path contains spaces.
- The extension starts the CLI with `PYTHONIOENCODING=utf-8`, so Turkish and other non-ASCII text in source files is passed through without encoding errors.
- Setting `ctxforge.executable` to a path does not use a shell, so `%VAR%` and other shell expansions are not applied.

## Troubleshooting

- "Could not start ... Install ctxforge (pip install ctxforge) or set ctxforge.executable": the command is not on `PATH` and the fallbacks failed. Install ctxforge in the interpreter that VS Code uses, or set `ctxforge.executable`.
- "Python could not find the ctxforge module": the interpreter has no ctxforge. Install it there, or point the setting to an interpreter that has it.
- Read the `ctxforge` output channel for the command line that was run and anything the CLI wrote to stderr.
- A pack that is larger than expected is still within the budget: the budget is a hard limit counted by the tokenizer in use. Lower `ctxforge.budget` to get less text.

## Scope

The extension runs only the commands listed above, inside the workspace root. It does not change files and does not send anything over the network: the CLI reads the repository on the local machine. Trace recording is off unless `CTXFORGE_TRACE=1` is set in the environment VS Code gives the CLI; the extension sets `CTXFORGE_SOURCE=vscode` so that traces record where a pack came from.
