import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, realpathSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, relative, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { isProductionUrl, loadConfig } from "../core/config.ts";
import { isWorkspaceTrusted } from "../core/files.ts";
import { bubblewrap } from "../core/sandbox.ts";
import { fence, sanitizeDiagnostic } from "../core/sanitize.ts";

export type IsolationPolicy = {
  base_origin: string;
  allowed_hosts: string[];
  auth_hosts: string[];
  allow_writes: boolean;
  allow_delete: boolean;
};
type ChildOutcome = { status: number | null; output: string; timedOut: boolean };
type ChildRunner = (
  cmd: string,
  args: string[],
  cwd: string,
  env: Record<string, string>,
  timeoutMs: number,
) => Promise<ChildOutcome>;
export type TestRunnerDeps = { run?: ChildRunner };

const SAFE_ENV_KEYS = ["PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "TZ", "NODE_ENV"] as const;
const preloadScript = [
  'import http from "node:http"; import https from "node:https";',
  'const policy = JSON.parse(process.env.DOKIMOS_TEST_POLICY || "{}");',
  'const readMethods = new Set(["GET", "HEAD", "OPTIONS"]);',
  'const normPort = (u) => u.port || (u.protocol === "https:" ? "443" : "80");',
  'const hostMatch = (u, rules) => (rules || []).some((raw) => { const rule = String(raw).toLowerCase(); const [rHost, rPort] = rule.includes(":") ? rule.split(":") : [rule, ""]; if (rPort && rPort !== normPort(u)) return false; const h = u.hostname.toLowerCase(); return rHost.startsWith("*.") ? h.endsWith(rHost.slice(1)) && h.length > rHost.length - 1 : h === rHost; });',
  'function checkRequest(rawUrl, method) { let url; try { url = new URL(rawUrl, policy.base_origin); } catch { throw new Error("Blocked by Dokimos test isolation policy: invalid destination URL."); } if (hostMatch(url, policy.auth_hosts) || !(url.origin === policy.base_origin || hostMatch(url, policy.allowed_hosts))) throw new Error("Blocked by Dokimos test isolation policy: unauthorized destination " + url.origin); const m = String(method || "GET").toUpperCase(); if (!readMethods.has(m)) { if (!policy.allow_writes) throw new Error("Blocked by Dokimos test isolation policy: disallowed write method " + m); if (m === "DELETE" && !policy.allow_delete) throw new Error("Blocked by Dokimos test isolation policy: disallowed DELETE"); } }',
  'const origFetch = globalThis.fetch; if (typeof origFetch === "function") { globalThis.fetch = async function(input, init) { const raw = typeof input === "string" ? input : input instanceof URL ? input.href : input?.url; checkRequest(raw, init?.method || (typeof input === "object" && input && "method" in input ? input.method : "GET")); return origFetch.call(this, input, init); }; }',
  'for (const [mod, proto] of [[http, "http:"], [https, "https:"]]) for (const fn of ["request", "get"]) { const orig = mod[fn]; mod[fn] = function(a, b, c) { const isUrl = typeof a === "string" || a instanceof URL; const raw = isUrl ? String(a) : (a?.protocol || proto) + "//" + (a?.hostname || a?.host || "localhost") + (a?.port ? ":" + a.port : "") + (a?.path || "/"); checkRequest(raw, isUrl ? (b && typeof b === "object" && b.method ? b.method : "GET") : (a?.method || "GET")); return orig.call(this, a, b, c); }; }',
].join("\n");

function buildPolicy(workspace: string, allowWrites: boolean): IsolationPolicy {
  const cfg = loadConfig(join(workspace, ".dokimos/config.toml"), { safe: true });
  if (allowWrites) {
    if (isProductionUrl(cfg.app.base_url))
      throw new Error("Mutating test runs are blocked on production URLs.");
    if (!cfg.policy.allow_writes.length || !isWorkspaceTrusted(workspace))
      throw new Error("Mutating test runs require a trusted workspace with [policy].allow_writes.");
  }
  return {
    base_origin: new URL(cfg.app.base_url).origin,
    allowed_hosts: [...cfg.app.allowed_hosts],
    auth_hosts: [...cfg.app.auth_hosts],
    allow_writes: allowWrites,
    allow_delete: allowWrites && cfg.policy.allow_writes.includes("cleanup_owned"),
  };
}

function resolveSpec(workspace: string, spec: string) {
  const root = realpathSync(workspace);
  const full = realpathSync(resolve(root, spec));
  const rel = relative(root, full);
  if (!rel || rel.startsWith("..") || rel.includes("\0") || !statSync(full).isFile())
    throw new Error("Test file must be a regular file inside the workspace.");
  return { root, full };
}

function safeEnvironment(policy: IsolationPolicy, preloadUrl: string) {
  const env: Record<string, string> = {};
  for (const key of SAFE_ENV_KEYS) if (process.env[key]) env[key] = process.env[key];
  env.BASE_URL = policy.base_origin;
  env.DOKIMOS_TEST_POLICY = JSON.stringify(policy);
  env.PLAYWRIGHT_TRACE = "off";
  env.PLAYWRIGHT_VIDEO = "off";
  env.PW_TEST_HTML_REPORT_OPEN = "never";
  env.NODE_OPTIONS = `--import=${preloadUrl}`;
  return env;
}

function parseRunnerArgs(args: string[]) {
  try {
    const {
      values,
      positionals: [spec, ...extra],
    } = parseArgs({
      args,
      allowPositionals: true,
      options: {
        "allow-writes": { type: "boolean", default: false },
        sandbox: { type: "boolean", default: false },
        runner: { type: "string" },
        timeout: { type: "string" },
      },
    });
    if (!spec || extra.length) throw new Error();
    const timeoutSec = values.timeout ? Number(values.timeout) : 30;
    const runner = values.runner ?? "auto";
    if (
      !Number.isInteger(timeoutSec) ||
      timeoutSec < 1 ||
      timeoutSec > 120 ||
      !["auto", "node", "playwright"].includes(runner)
    )
      throw new Error();
    return {
      spec,
      allowWrites: !!values["allow-writes"],
      sandbox: !!values.sandbox,
      runner: runner as "auto" | "node" | "playwright",
      timeoutMs: timeoutSec * 1000,
    };
  } catch {
    throw new Error(
      "Use run-tests <spec-file> [--runner auto|node|playwright] [--sandbox] [--allow-writes] [--timeout 1..120].",
    );
  }
}

function selectCommand(
  runner: "auto" | "node" | "playwright",
  root: string,
  target: string,
  sandbox: boolean,
  tempDir: string,
) {
  const pwBin = join(root, "node_modules/.bin/playwright");
  const wantPw =
    runner === "playwright" || (runner === "auto" && /\.spec\.[jt]sx?$/i.test(target) && existsSync(pwBin));
  if (wantPw && !existsSync(pwBin)) throw new Error("Local Playwright binary not found in workspace.");
  const baseCmd = wantPw ? pwBin : process.execPath;
  const baseArgs = wantPw
    ? ["test", target, "--trace=off", "--video=off", "--reporter=line"]
    : ["--test", target];
  const kind = wantPw ? ("playwright" as const) : ("node" as const);
  if (!sandbox) return { cmd: baseCmd, args: baseArgs, kind };
  const [bwrap, ...bwrapFlags] = bubblewrap({ network: true });
  const mounts = ["/usr", "/lib", "/lib64", "/bin", "/etc/ssl", "/etc/resolv.conf"].filter(existsSync);
  const args = [
    ...bwrapFlags,
    ...mounts.flatMap((m) => ["--ro-bind", m, m]),
    "--ro-bind",
    root,
    root,
    "--bind",
    tempDir,
    tempDir,
    "--chdir",
    root,
    "--",
    baseCmd,
    ...baseArgs,
  ];
  return { cmd: bwrap, args, kind };
}

function defaultRunChild(
  cmd: string,
  args: string[],
  cwd: string,
  env: Record<string, string>,
  timeoutMs: number,
): Promise<ChildOutcome> {
  return new Promise((resolveRun) => {
    const child = spawn(cmd, args, { cwd, env, stdio: ["ignore", "pipe", "pipe"] });
    const chunks: Buffer[] = [];
    let bytes = 0;
    let timedOut = false;
    const collect = (chunk: Buffer) => {
      if (bytes >= 2 * 1024 * 1024) return;
      const take = chunk.subarray(0, 2 * 1024 * 1024 - bytes);
      chunks.push(take);
      bytes += take.length;
    };
    child.stdout.on("data", collect);
    child.stderr.on("data", collect);
    const timer = setTimeout(() => {
      timedOut = true;
      child.kill("SIGKILL");
    }, timeoutMs);
    const finish = (status: number | null) => {
      clearTimeout(timer);
      resolveRun({ status, output: Buffer.concat(chunks).toString("utf8"), timedOut });
    };
    child.on("close", finish);
    child.on("error", () => finish(1));
  });
}

export async function runIsolatedTests(args: string[], workspace = process.cwd(), deps: TestRunnerDeps = {}) {
  const { spec, allowWrites, sandbox, runner, timeoutMs } = parseRunnerArgs(args);
  const policy = buildPolicy(workspace, allowWrites);
  const { root, full } = resolveSpec(workspace, spec);
  const dir = mkdtempSync(join(tmpdir(), "dokimos-test-iso-"));
  const preload = join(dir, "preload.mjs");
  try {
    writeFileSync(preload, preloadScript, { mode: 0o600 });
    const env = safeEnvironment(policy, pathToFileURL(preload).href);
    const chosen = selectCommand(runner, root, full, sandbox, dir);
    const exec = deps.run ?? defaultRunChild;
    const { status: code, output, timedOut } = await exec(chosen.cmd, chosen.args, root, env, timeoutMs);
    const sanitized = sanitizeDiagnostic(output, 6000);
    const status = timedOut ? "TIMEOUT" : code === 0 ? "PASS" : "FAIL";
    return {
      ok: status === "PASS",
      status,
      exitCode: code ?? 1,
      policy,
      runner: chosen.kind,
      output: `run-tests ${status} (runner=${chosen.kind}, sandbox=${sandbox ? "bwrap" : "off"}, writes=${allowWrites ? "policy" : "blocked"})\n${fence(sanitized || "(no output)")}`,
    };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
