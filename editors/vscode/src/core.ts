// Pure logic: no vscode API here, so it can be unit-tested with plain node.

export type Format = "markdown" | "xml" | "json";
export type Backend = "default" | "regex" | "treesitter";

export interface PackItem {
  id: string;
  kind: string;
  lines: [number, number];
  resolution: "full" | "signature" | "name" | string;
  score: number;
  tokens: number;
  reasons: string[];
  text: string;
}
export interface PackFile {
  path: string;
  language: string;
  score: number;
  items: PackItem[];
}
export interface PackJson {
  ctxforge: string;
  mode: string;
  query: string | null;
  budget: number;
  files: PackFile[];
}
export interface Summary {
  used: number;
  budget: number;
}

export type Semantic = "auto" | "off" | "builtin" | "external";

export interface CliOptions {
  command: "pack" | "map" | "explain";
  root: string;
  budget: number;
  format?: Format;
  backend?: Backend;
  semantic?: Semantic;
  package?: string;
  query?: string;
  diff?: boolean | string;
  files?: string[];
  top?: number;
}

/** Split a command line into argv without a shell. Supports double/single quotes. */
export function splitCommand(cmd: string): string[] {
  const out: string[] = [];
  let cur = "";
  let quote: string | null = null;
  let has = false;
  for (const ch of cmd.trim()) {
    if (quote) {
      if (ch === quote) quote = null;
      else cur += ch;
    } else if (ch === '"' || ch === "'") {
      quote = ch;
      has = true;
    } else if (/\s/.test(ch)) {
      if (cur || has) out.push(cur);
      cur = "";
      has = false;
    } else {
      cur += ch;
    }
  }
  if (cur || has) out.push(cur);
  return out;
}

/** Build {file,args} for execFile. Throws on empty executable. */
export function buildInvocation(executable: string, o: CliOptions): { file: string; args: string[] } {
  const parts = splitCommand(executable);
  if (parts.length === 0) throw new Error("ctxforge.executable is empty");
  const [file, ...pre] = parts;
  const args = [...pre, o.command];
  if (o.backend && o.backend !== "default") args.push("--backend", o.backend);
  if (o.semantic && o.semantic !== "auto") args.push("--semantic", o.semantic);
  if (o.package && o.package.trim()) args.push("--package", o.package.trim());
  if (o.query) args.push("-q", o.query);
  if (o.diff) {
    if (typeof o.diff === "string" && o.diff) args.push(`--diff=${o.diff}`);
    else args.push("--diff");
  }
  if (o.files && o.files.length) args.push("--files", ...o.files);
  args.push("-b", String(Math.max(1, Math.floor(o.budget))));
  if (o.command === "explain" && o.top) args.push("--top", String(o.top));
  // explain only knows text|json (json is what the extension consumes)
  if (o.format && (o.command !== "explain" || o.format === "json")) args.push("-f", o.format);
  // PATH last; "--" avoids any option confusion with --files nargs="+".
  args.push("--", o.root);
  return { file, args };
}

/** Parse JSON output of pack/map. Tolerates leading noise before the first '{'. */
export function parsePackJson(stdout: string): PackJson {
  const i = stdout.indexOf("{");
  if (i < 0) throw new Error("ctxforge produced no JSON output");
  let data: unknown;
  try {
    data = JSON.parse(stdout.slice(i));
  } catch (e) {
    throw new Error("Could not parse ctxforge JSON: " + (e as Error).message);
  }
  const d = data as Partial<PackJson>;
  if (!d || !Array.isArray(d.files)) throw new Error("Unexpected ctxforge JSON shape (no 'files')");
  for (const f of d.files) {
    if (!Array.isArray(f.items)) f.items = [];
    for (const it of f.items) {
      if (!Array.isArray(it.reasons)) it.reasons = [];
      if (!Array.isArray(it.lines)) it.lines = [1, 1];
    }
  }
  return d as PackJson;
}

/** Parse stderr summary: "ctxforge: 972/1000 tokens (97.2%) | ..." */
export function parseSummary(stderr: string): Summary | undefined {
  const m = /ctxforge:\s*(\d+)\s*\/\s*(\d+)\s*tokens/.exec(stderr);
  return m ? { used: Number(m[1]), budget: Number(m[2]) } : undefined;
}

/** Fallback when stderr has no summary: sum item tokens from JSON. */
export function summaryFromJson(p: PackJson): Summary {
  let used = 0;
  for (const f of p.files) for (const it of f.items) used += it.tokens || 0;
  return { used, budget: p.budget };
}

export function formatTokens(n: number): string {
  if (n < 1000) return String(n);
  const k = n / 1000;
  const s = k >= 100 ? k.toFixed(0) : k.toFixed(1);
  return s.replace(/\.0$/, "") + "k";
}

/** Status bar text, e.g. "ctx 7.9k/8k". */
export function statusText(s: Summary | undefined): string {
  if (!s) return "ctx –";
  return `ctx ${formatTokens(s.used)}/${formatTokens(s.budget)}`;
}

/** Short, readable stderr digest for error messages. */
export function summarizeStderr(stderr: string, maxLines = 4, maxLen = 400): string {
  const lines = stderr.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  if (!lines.length) return "";
  // Python tracebacks: the last line is the useful one.
  const tail = lines.slice(-maxLines).join("\n");
  return tail.length > maxLen ? "…" + tail.slice(-maxLen) : tail;
}

export interface ExecErrorLike {
  code?: string | number;
  killed?: boolean;
  signal?: string | null;
  message?: string;
}

/** Alternative launchers tried, in order, when the default `ctxforge` command is not on PATH. */
export function fallbackExecutables(executable: string, platform: string = process.platform): string[] {
  const parts = splitCommand(executable);
  if (parts.length !== 1 || !/^(.*[\\/])?ctxforge(\.exe|\.cmd)?$/i.test(parts[0])) return [];
  return platform === "win32"
    ? ["python -m ctxforge", "py -m ctxforge"]
    : ["python3 -m ctxforge", "python -m ctxforge"];
}

/** True if the failure means "this launcher does not exist / has no ctxforge" (worth trying the next one). */
export function isLauncherMissing(err: ExecErrorLike, stderr: string): boolean {
  return err.code === "ENOENT" || /No module named ctxforge/i.test(stderr);
}

export function describeExecError(err: ExecErrorLike, executable: string, stderr: string): string {
  if (err.code === "ENOENT") {
    return `Could not start "${executable}". Install ctxforge (pip install ctxforge) or set ctxforge.executable (e.g. "python -m ctxforge" or "py -m ctxforge").`;
  }
  if (err.code === "ERR_CHILD_PROCESS_STDIO_MAXBUFFER") {
    return "ctxforge output exceeded the buffer limit; lower ctxforge.budget.";
  }
  const s = summarizeStderr(stderr);
  if (/No module named ctxforge/i.test(stderr)) {
    return `Python could not find the ctxforge module. Install it with pip or fix ctxforge.executable.\n${s}`;
  }
  const code = typeof err.code === "number" ? ` (exit ${err.code})` : "";
  return `ctxforge failed${code}${s ? ": " + s : err.message ? ": " + err.message : ""}`;
}

export interface ExplainRowJson {
  rank: number;
  key: string;
  path: string;
  kind: string;
  lines: [number, number] | null;
  score: number;
  resolution: string | null; // null = candidate that was not selected
  tokens: number;
  reasons: string[];
}
export interface ExplainJson {
  ctxforge: string;
  mode: string;
  query: string | null;
  budget: number;
  used_tokens: number;
  rows: ExplainRowJson[];
}

/** Parse `ctxforge explain -f json`. Tolerates leading noise before the first '{'. */
export function parseExplainJson(stdout: string): ExplainJson {
  const i = stdout.indexOf("{");
  if (i < 0) throw new Error("ctxforge produced no JSON output");
  let data: unknown;
  try {
    data = JSON.parse(stdout.slice(i));
  } catch (e) {
    throw new Error("Could not parse ctxforge JSON: " + (e as Error).message);
  }
  const d = data as Partial<ExplainJson>;
  if (!d || !Array.isArray(d.rows)) throw new Error("Unexpected ctxforge JSON shape (no 'rows')");
  for (const r of d.rows) {
    if (!Array.isArray(r.reasons)) r.reasons = [];
    if (r.resolution === undefined) r.resolution = null;
    if (typeof r.path !== "string") r.path = r.key.split("::")[0];
  }
  return d as ExplainJson;
}

export interface Row {
  file: string;
  symbol: string;
  kind: string;
  score: number;
  resolution: string;
  tokens: number;
  reasons: string[];
  line: number;
  endLine: number;
  selected: boolean;
}

/** Flatten pack/map JSON into table rows sorted by score desc. */
export function toRows(p: PackJson): Row[] {
  const rows: Row[] = [];
  for (const f of p.files) {
    for (const it of f.items) {
      const idx = it.id.indexOf("::");
      rows.push({
        file: f.path,
        symbol: idx >= 0 ? it.id.slice(idx + 2) : it.id === f.path ? "(file)" : it.id,
        kind: it.kind,
        score: it.score,
        resolution: it.resolution,
        tokens: it.tokens,
        reasons: it.reasons,
        line: it.lines[0],
        endLine: it.lines[1],
        selected: true,
      });
    }
  }
  rows.sort((a, b) => b.score - a.score);
  return rows;
}

/** Explain rows in rank order; unselected candidates are flagged (shown greyed out). */
export function explainRows(e: ExplainJson): Row[] {
  return e.rows.map((r) => {
    const idx = r.key.indexOf("::");
    return {
      file: r.path,
      symbol: idx >= 0 ? r.key.slice(idx + 2) : "(file)",
      kind: r.kind,
      score: r.score,
      resolution: r.resolution ?? "–",
      tokens: r.tokens,
      reasons: r.reasons,
      line: r.lines ? r.lines[0] : 1,
      endLine: r.lines ? r.lines[1] : 1,
      selected: r.resolution !== null,
    };
  });
}

export function escapeHtml(s: string): string {
  return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c] as string));
}

/** Convert absolute path to repo-relative with forward slashes (for --files). */
export function relativeTo(root: string, abs: string): string {
  const norm = (p: string) => p.replace(/\\/g, "/");
  const r = norm(root).replace(/\/+$/, "");
  const a = norm(abs);
  const ci = process.platform === "win32" || /^[a-zA-Z]:\//.test(r);
  const starts = ci ? a.toLowerCase().startsWith(r.toLowerCase() + "/") : a.startsWith(r + "/");
  return starts ? a.slice(r.length + 1) : a;
}
