import { execFile, ChildProcess } from "node:child_process";
import { buildInvocation, CliOptions, describeExecError, ExecErrorLike, fallbackExecutables, isLauncherMissing } from "./core";

export interface RunResult {
  stdout: string;
  stderr: string;
}

export class CancelledError extends Error {
  constructor() {
    super("cancelled");
  }
}

/** Launcher that worked last time (so the fallbacks are probed only once per session). */
let working: string | undefined;

/**
 * Run the ctxforge CLI. If the configured launcher is the bare `ctxforge` and it is not
 * installed on PATH, fall back to `python -m ctxforge` / `py -m ctxforge` (Windows) automatically.
 */
export async function runCli(
  executable: string,
  opts: CliOptions,
  onCancel?: (kill: () => void) => void
): Promise<RunResult> {
  const tries = [executable, ...fallbackExecutables(executable)];
  if (working && tries.includes(working)) tries.unshift(working);
  let firstErr: unknown;
  for (const exe of [...new Set(tries)]) {
    try {
      const r = await runOnce(exe, opts, onCancel);
      if (tries.length > 1) working = exe;
      return r;
    } catch (e) {
      firstErr ??= e;
      if (!(e instanceof LauncherMissing)) throw e;
    }
  }
  throw new Error((firstErr as Error)?.message ?? "ctxforge could not be started");
}

class LauncherMissing extends Error {}

/** Run the ctxforge CLI without a shell. `isCancelled` hooks cancellation. */
function runOnce(
  executable: string,
  opts: CliOptions,
  onCancel?: (kill: () => void) => void
): Promise<RunResult> {
  return new Promise((resolve, reject) => {
    let inv;
    try {
      inv = buildInvocation(executable, opts);
    } catch (e) {
      reject(e);
      return;
    }
    let cancelled = false;
    const child: ChildProcess = execFile(
      inv.file,
      inv.args,
      { cwd: opts.root, maxBuffer: 256 * 1024 * 1024, windowsHide: true, encoding: "utf8", env: { ...process.env, PYTHONIOENCODING: "utf-8", CTXFORGE_SOURCE: "vscode" } },
      (err, stdout, stderr) => {
        if (cancelled) return reject(new CancelledError());
        if (err) {
          const msg = new Error(describeExecError(err as ExecErrorLike, executable, String(stderr)));
          if (isLauncherMissing(err as ExecErrorLike, String(stderr))) {
            const m = new LauncherMissing(msg.message);
            return reject(m);
          }
          return reject(msg);
        }
        resolve({ stdout: String(stdout), stderr: String(stderr) });
      }
    );
    onCancel?.(() => {
      cancelled = true;
      child.kill();
    });
  });
}
