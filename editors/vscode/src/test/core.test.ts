import test from "node:test";
import assert from "node:assert/strict";
import * as c from "../core";

test("splitCommand handles quotes", () => {
  assert.deepEqual(c.splitCommand("ctxforge"), ["ctxforge"]);
  assert.deepEqual(c.splitCommand("python -m ctxforge"), ["python", "-m", "ctxforge"]);
  assert.deepEqual(c.splitCommand('"C:\\Program Files\\py\\python.exe" -m ctxforge'), ["C:\\Program Files\\py\\python.exe", "-m", "ctxforge"]);
  assert.deepEqual(c.splitCommand("   "), []);
});

test("buildInvocation pack with query, files, backend", () => {
  const r = c.buildInvocation("python -m ctxforge", { command: "pack", root: "/r", budget: 4000.7, format: "json", backend: "regex", query: "a b", files: ["x.py", "y z.py"] });
  assert.equal(r.file, "python");
  assert.deepEqual(r.args, ["-m", "ctxforge", "pack", "--backend", "regex", "-q", "a b", "--files", "x.py", "y z.py", "-b", "4000", "-f", "json", "--", "/r"]);
});

test("buildInvocation diff and default backend", () => {
  const a = c.buildInvocation("ctxforge", { command: "pack", root: "/r", budget: 800, diff: true });
  assert.deepEqual(a.args, ["pack", "--diff", "-b", "800", "--", "/r"]);
  const b = c.buildInvocation("ctxforge", { command: "map", root: "/r", budget: 10, backend: "default", diff: "main" });
  assert.ok(b.args.includes("--diff=main"));
  assert.throws(() => c.buildInvocation("", { command: "pack", root: "/r", budget: 1 }));
});

test("parseSummary and status text", () => {
  const s = c.parseSummary("ctxforge: 7912/8000 tokens (98.9%) | 12 selected");
  assert.deepEqual(s, { used: 7912, budget: 8000 });
  assert.equal(c.statusText(s), "ctx 7.9k/8k");
  assert.equal(c.statusText({ used: 972, budget: 1000 }), "ctx 972/1k");
  assert.equal(c.statusText(undefined), "ctx –");
  assert.equal(c.parseSummary("nothing"), undefined);
  assert.equal(c.formatTokens(128000), "128k");
});

const sample = JSON.stringify({
  ctxforge: "0.1.0", mode: "pack", query: "q", budget: 800,
  files: [{ path: "a.py", language: "python", score: 0.5, items: [
    { id: "a.py::f", kind: "function", lines: [3, 9], resolution: "full", score: 0.4, tokens: 10, reasons: ["r1"], text: "x" },
    { id: "a.py::g", kind: "function", lines: [12, 15], resolution: "signature", score: 0.9, tokens: 5, reasons: ["r2"], text: "y" },
  ] }],
});

test("parsePackJson / toRows / summaryFromJson", () => {
  const p = c.parsePackJson("noise\n" + sample);
  const rows = c.toRows(p);
  assert.equal(rows[0].symbol, "g");
  assert.equal(rows[0].line, 12);
  assert.deepEqual(c.summaryFromJson(p), { used: 15, budget: 800 });
  assert.throws(() => c.parsePackJson("no json"));
  assert.throws(() => c.parsePackJson("{\"a\":1}"));
  assert.throws(() => c.parsePackJson("{broken"));
});

test("error descriptions", () => {
  assert.match(c.describeExecError({ code: "ENOENT" }, "ctxforge", ""), /ctxforge\.executable/);
  assert.match(c.describeExecError({ code: 2 }, "ctxforge", "usage\nerror: bad"), /exit 2.*bad/s);
  assert.match(c.describeExecError({ code: 1 }, "python -m ctxforge", "No module named ctxforge"), /Python could not find/);
});

test("relativeTo and escapeHtml", () => {
  assert.equal(c.relativeTo("C:\\w\\p", "C:\\w\\p\\src\\a.py"), "src/a.py");
  assert.equal(c.relativeTo("/w/p", "/w/p/src/a.py"), "src/a.py");
  assert.equal(c.escapeHtml("<a&\"'>"), "&lt;a&amp;&quot;&#39;&gt;");
});

test("buildInvocation semantic, package and explain json", () => {
  const r = c.buildInvocation("ctxforge", { command: "explain", root: "/r", budget: 800, format: "json", semantic: "off", package: " @acme/ui ", query: "q", top: 60 });
  assert.deepEqual(r.args, ["explain", "--semantic", "off", "--package", "@acme/ui", "-q", "q", "-b", "800", "--top", "60", "-f", "json", "--", "/r"]);
  const d = c.buildInvocation("ctxforge", { command: "pack", root: "/r", budget: 100, semantic: "auto", package: "" });
  assert.ok(!d.args.includes("--semantic") && !d.args.includes("--package"));
  const m = c.buildInvocation("ctxforge", { command: "explain", root: "/r", budget: 100, format: "markdown" });
  assert.ok(!m.args.includes("-f"));
});

test("fallback launchers", () => {
  assert.deepEqual(c.fallbackExecutables("ctxforge", "win32"), ["python -m ctxforge", "py -m ctxforge"]);
  assert.deepEqual(c.fallbackExecutables("ctxforge", "linux"), ["python3 -m ctxforge", "python -m ctxforge"]);
  assert.deepEqual(c.fallbackExecutables("python -m ctxforge", "win32"), []);
  assert.deepEqual(c.fallbackExecutables("C:\\Tools\\ctxforge.exe", "win32").length, 2);
  assert.equal(c.isLauncherMissing({ code: "ENOENT" }, ""), true);
  assert.equal(c.isLauncherMissing({ code: 1 }, "No module named ctxforge"), true);
  assert.equal(c.isLauncherMissing({ code: 1 }, "boom"), false);
});

const explainSample = JSON.stringify({
  ctxforge: "0.2.0", mode: "explain", query: "q", budget: 800, used_tokens: 40,
  rows: [
    { rank: 1, key: "a.py::f", path: "a.py", kind: "function", lines: [3, 9], score: 0.9, resolution: "full", tokens: 30, reasons: ["r"] },
    { rank: 2, key: "b.py", path: "b.py", kind: "file", lines: null, score: 0.2, resolution: null, tokens: 0, reasons: [] },
  ],
});

test("parseExplainJson / explainRows mark unselected rows", () => {
  const e = c.parseExplainJson("warn\n" + explainSample);
  const rows = c.explainRows(e);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].selected, true);
  assert.equal(rows[0].symbol, "f");
  assert.equal(rows[1].selected, false);
  assert.equal(rows[1].resolution, "–");
  assert.equal(rows[1].line, 1);
  assert.throws(() => c.parseExplainJson("{\"files\":[]}"));
  assert.throws(() => c.parseExplainJson("nope"));
});
