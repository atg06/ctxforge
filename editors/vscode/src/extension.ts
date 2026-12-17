import * as vscode from "vscode";
import * as path from "node:path";
import {
  CliOptions, Format, Backend, Semantic, PackJson, Summary, parsePackJson, parseSummary, summaryFromJson,
  statusText, summarizeStderr, relativeTo, toRows, Row, escapeHtml, parseExplainJson, explainRows,
} from "./core";
import { runCli, CancelledError } from "./runner";

let status: vscode.StatusBarItem;
let out: vscode.OutputChannel;
let panel: vscode.WebviewPanel | undefined;

function cfg() {
  const c = vscode.workspace.getConfiguration("ctxforge");
  return {
    executable: c.get<string>("executable", "ctxforge"),
    budget: c.get<number>("budget", 8000),
    format: c.get<Format>("format", "markdown"),
    output: c.get<"clipboard" | "editor" | "both">("output", "clipboard"),
    backend: c.get<Backend>("backend", "default"),
    semantic: c.get<Semantic>("semantic", "auto"),
    package: c.get<string>("package", ""),
  };
}

function workspaceRoot(): string | undefined {
  const ed = vscode.window.activeTextEditor;
  if (ed) {
    const f = vscode.workspace.getWorkspaceFolder(ed.document.uri);
    if (f) return f.uri.fsPath;
  }
  return vscode.workspace.workspaceFolders?.[0]?.uri.fsPath;
}

function setStatus(s: Summary | undefined, tip?: string) {
  status.text = "$(package) " + statusText(s);
  status.tooltip = tip ?? "ctxforge: tokens used / budget of the last pack";
  status.show();
}

async function run(title: string, o: Omit<CliOptions, "root" | "budget"> & { budget?: number }) {
  const root = workspaceRoot();
  if (!root) {
    vscode.window.showErrorMessage("ctxforge: open a folder first.");
    return undefined;
  }
  const c = cfg();
  const opts: CliOptions = { ...o, root, budget: o.budget ?? c.budget, backend: c.backend, semantic: c.semantic, package: c.package };
  try {
    return await vscode.window.withProgress(
      { location: vscode.ProgressLocation.Notification, title: `ctxforge: ${title}`, cancellable: true },
      (_p, token) =>
        new Promise<{ stdout: string; stderr: string; opts: CliOptions }>((resolve, reject) => {
          runCli(c.executable, opts, (kill) => token.onCancellationRequested(kill)).then(
            (r) => resolve({ ...r, opts }),
            reject
          );
        })
    );
  } catch (e) {
    if (e instanceof CancelledError) return undefined;
    out.appendLine(String((e as Error).message));
    const pick = await vscode.window.showErrorMessage((e as Error).message, "Show Output", "Open Settings");
    if (pick === "Show Output") out.show(true);
    if (pick === "Open Settings") vscode.commands.executeCommand("workbench.action.openSettings", "ctxforge");
    return undefined;
  }
}

async function deliver(text: string, language: string) {
  const mode = cfg().output;
  if (mode === "clipboard" || mode === "both") {
    await vscode.env.clipboard.writeText(text);
  }
  if (mode === "editor" || mode === "both") {
    const doc = await vscode.workspace.openTextDocument({ content: text, language });
    await vscode.window.showTextDocument(doc, { preview: false });
  }
  const where = mode === "both" ? "copied and opened" : mode === "clipboard" ? "copied to clipboard" : "opened in editor";
  return where;
}

function langFor(f: Format): string {
  return f === "json" ? "json" : f === "xml" ? "xml" : "markdown";
}

async function packFlow(title: string, o: Omit<CliOptions, "root" | "budget" | "format" | "command"> & { budget?: number }) {
  const c = cfg();
  const r = await run(title, { ...o, command: "pack", format: c.format });
  if (!r) return;
  let summary = parseSummary(r.stderr);
  if (!summary) {
    try {
      summary = summaryFromJson(parsePackJson(r.stdout));
    } catch {
      summary = undefined;
    }
  }
  setStatus(summary, r.stderr ? summarizeStderr(r.stderr, 2) : undefined);
  if (r.stderr.trim()) out.appendLine(r.stderr.trim());
  const where = await deliver(r.stdout, langFor(c.format));
  vscode.window.setStatusBarMessage(`ctxforge: ${statusText(summary)} ${where}`, 5000);
}

async function cmdPack() {
  const q = await vscode.window.showInputBox({ prompt: "Task / question to pack context for", placeHolder: "e.g. fix token budget overflow in packer", ignoreFocusOut: true });
  if (!q) return;
  const b = await vscode.window.showInputBox({
    prompt: "Token budget", value: String(cfg().budget), ignoreFocusOut: true,
    validateInput: (v) => (/^\d+$/.test(v) && Number(v) >= 100 ? undefined : "Enter an integer >= 100"),
  });
  if (!b) return;
  await packFlow("packing context", { query: q, budget: Number(b) });
}

async function cmdPackDiff() {
  await packFlow("packing current diff", { diff: true });
}

function activeSeed(): { file?: string; sel?: string } {
  const ed = vscode.window.activeTextEditor;
  const root = workspaceRoot();
  if (!ed || !root || ed.document.uri.scheme !== "file") return {};
  const sel = ed.selection.isEmpty ? undefined : ed.document.getText(ed.selection).trim();
  return { file: relativeTo(root, ed.document.uri.fsPath), sel };
}

async function cmdPackSelection() {
  const { file, sel } = activeSeed();
  if (!file) {
    vscode.window.showWarningMessage("ctxforge: open a file from the workspace first.");
    return;
  }
  await packFlow("packing selection/file", { files: [file], query: sel ? sel.slice(0, 2000) : undefined });
}

async function showTable(title: string, rows: Row[], summary: Summary | undefined) {
  if (!panel) {
    panel = vscode.window.createWebviewPanel("ctxforge.results", title, vscode.ViewColumn.Beside, { enableScripts: true });
    panel.onDidDispose(() => (panel = undefined));
    panel.webview.onDidReceiveMessage(async (m: { file: string; line: number }) => {
      const root = workspaceRoot();
      if (!root || !m || typeof m.file !== "string") return;
      const abs = path.resolve(root, m.file);
      if (path.relative(root, abs).startsWith("..")) return; // stay inside workspace
      const doc = await vscode.workspace.openTextDocument(vscode.Uri.file(abs));
      const line = Math.max(0, (Number(m.line) || 1) - 1);
      const pos = new vscode.Position(line, 0);
      await vscode.window.showTextDocument(doc, { selection: new vscode.Range(pos, pos), viewColumn: vscode.ViewColumn.One });
    });
  }
  panel.title = title;
  panel.webview.html = renderHtml(title, rows, summary);
  panel.reveal(vscode.ViewColumn.Beside, true);
}

function renderHtml(title: string, rows: Row[], s: Summary | undefined): string {
  const nonce = Math.random().toString(36).slice(2) + Date.now().toString(36);
  const body = rows
    .map(
      (r) => `<tr class="${r.selected ? "" : "dim"}" data-file="${escapeHtml(r.file)}" data-line="${r.line}">
<td>${escapeHtml(r.file)}:${r.line}</td><td>${escapeHtml(r.symbol)}</td><td>${escapeHtml(r.kind)}</td>
<td class="n">${r.score.toFixed(3)}</td><td>${escapeHtml(r.resolution)}</td><td class="n">${r.tokens}</td>
<td>${r.reasons.map((x) => escapeHtml(x)).join("<br>")}</td></tr>`
    )
    .join("\n");
  return `<!DOCTYPE html><html><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'nonce-${nonce}'; script-src 'nonce-${nonce}';">
<style nonce="${nonce}">
body{font-family:var(--vscode-font-family);color:var(--vscode-foreground);padding:8px}
table{border-collapse:collapse;width:100%}th,td{padding:4px 8px;text-align:left;vertical-align:top;border-bottom:1px solid var(--vscode-panel-border)}
th{cursor:pointer;position:sticky;top:0;background:var(--vscode-editor-background)}
tbody tr{cursor:pointer}tbody tr:hover{background:var(--vscode-list-hoverBackground)}.n{text-align:right;font-variant-numeric:tabular-nums}
td:last-child{font-size:.9em;opacity:.85}tr.dim td{opacity:.45;color:var(--vscode-disabledForeground)}input{width:100%;margin:6px 0;padding:4px;background:var(--vscode-input-background);color:var(--vscode-input-foreground);border:1px solid var(--vscode-input-border)}
</style></head><body>
<h3>${escapeHtml(title)} <small>${rows.length} items${s ? ` · ${escapeHtml(statusText(s))} tokens` : ""}</small></h3>
<input id="f" placeholder="Filter…">
<table id="t"><thead><tr><th>File</th><th>Symbol</th><th>Kind</th><th>Score</th><th>Resolution</th><th>Tokens</th><th>Reasons</th></tr></thead><tbody>
${body}</tbody></table>
<script nonce="${nonce}">
const vscode=acquireVsCodeApi();const tb=document.querySelector('#t tbody');
tb.addEventListener('click',e=>{const tr=e.target.closest('tr');if(tr)vscode.postMessage({file:tr.dataset.file,line:Number(tr.dataset.line)});});
document.getElementById('f').addEventListener('input',e=>{const q=e.target.value.toLowerCase();for(const tr of tb.rows)tr.style.display=tr.textContent.toLowerCase().includes(q)?'':'none';});
document.querySelectorAll('th').forEach((th,i)=>th.addEventListener('click',()=>{const rs=[...tb.rows];const num=[3,5].includes(i);const d=th.dataset.d=th.dataset.d==='1'?'-1':'1';
rs.sort((a,b)=>{const x=a.cells[i].textContent,y=b.cells[i].textContent;return (num?x-y:x.localeCompare(y))*Number(d);});rs.forEach(r=>tb.appendChild(r));}));
</script></body></html>`;
}

async function tableFlow(title: string, o: Omit<CliOptions, "root" | "budget" | "format">, budget?: number) {
  const r = await run(title, { ...o, format: "json", budget });
  if (!r) return;
  try {
    const p = parsePackJson(r.stdout);
    const s = parseSummary(r.stderr) ?? summaryFromJson(p);
    if (o.command === "pack" || o.command === "explain") setStatus(s);
    if (r.stderr.trim()) out.appendLine(r.stderr.trim());
    await showTable(title, toRows(p), s);
  } catch (e) {
    vscode.window.showErrorMessage("ctxforge: " + (e as Error).message);
  }
}

async function cmdRepoMap() {
  const b = cfg().budget;
  await tableFlow("ctxforge: Repo Map", { command: "map" }, Math.min(b, 4000));
}

async function explainFlow(q: string, file: string | undefined) {
  const r = await run("explaining ranking", { command: "explain", format: "json", query: q.slice(0, 2000),
    files: file ? [file] : undefined, top: 60 });
  if (!r) return;
  try {
    const e = parseExplainJson(r.stdout);
    const s: Summary = { used: e.used_tokens, budget: e.budget };
    setStatus(s);
    if (r.stderr.trim()) out.appendLine(r.stderr.trim());
    await showTable("ctxforge: Explain (greyed out = not selected)", explainRows(e), s);
  } catch (err) {
    vscode.window.showErrorMessage("ctxforge: " + (err as Error).message);
  }
}

async function cmdExplain() {
  const ed = vscode.window.activeTextEditor;
  let q = ed && !ed.selection.isEmpty ? ed.document.getText(ed.selection).trim() : "";
  if (!q) q = (await vscode.window.showInputBox({ prompt: "Query to explain (or select text first)", ignoreFocusOut: true })) ?? "";
  if (!q) return;
  const { file } = activeSeed();
  await explainFlow(q, file);
}

export function activate(ctx: vscode.ExtensionContext) {
  out = vscode.window.createOutputChannel("ctxforge");
  status = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Right, 50);
  status.command = "ctxforge.pack";
  setStatus(undefined);
  const reg = (id: string, fn: () => Promise<void>) => vscode.commands.registerCommand(id, fn);
  ctx.subscriptions.push(
    out, status,
    reg("ctxforge.pack", cmdPack),
    reg("ctxforge.packDiff", cmdPackDiff),
    reg("ctxforge.packSelection", cmdPackSelection),
    reg("ctxforge.repoMap", cmdRepoMap),
    reg("ctxforge.explainSelection", cmdExplain)
  );
}

export function deactivate() {}
