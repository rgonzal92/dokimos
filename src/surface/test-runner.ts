import { spawn } from "node:child_process";
import { mkdtempSync, realpathSync, rmSync, statSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, relative, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { loadConfig } from "../core/config.ts";
import { isWorkspaceTrusted } from "../core/files.ts";
import { fence, sanitizeDiagnostic } from "../core/sanitize.ts";

export type IsolationPolicy = {
  base_origin: string;
  allowed_hosts: string[];
  auth_hosts: string[];
  allow_writes: boolean;
  allow_delete: boolean;
};

const SAFE_ENV_KEYS = ["PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "TZ", "NODE_ENV"] as const;

const preloadScript = `import http from "node:http";
import https from "node:https";
const policy = JSON.parse(process.env.DOKIMOS_TEST_POLICY || "{}");
const readMethods = new Set(["GET", "HEAD", "OPTIONS"]);
const hostMatch = (host, rules) => (rules || []).some((r) => {
  const h = host.toLowerCase(), rule = String(r).toLowerCase();
  return rule.startsWith("*.") ? h.endsWith(rule.slice(1)) && h.length > rule.length - 1 : h === rule;
});
function checkRequest(rawUrl, method) {
  let url;
  try { url = new URL(rawUrl, policy.base_origin); }
  catch { throw new Error("Blocked by Dokimos test isolation policy: invalid destination URL."); }
  const host = url.port ? url.hostname + ":" + url.port : url.hostname;
  const auth = hostMatch(host, policy.auth_hosts) || hostMatch(url.hostname, policy.auth_hosts);
  const ok = url.origin === policy.base_origin || hostMatch(host, policy.allowed_hosts) || hostMatch(url.hostname, policy.allowed_hosts);
  if (auth || !ok) throw new Error("Blocked by Dokimos test isolation policy: unauthorized destination " + url.origin);
  const m = String(method || "GET").toUpperCase();
  if (!readMethods.has(m)) {
    if (!policy.allow_writes) throw new Error("Blocked by Dokimos test isolation policy: disallowed write method " + m);
    if (m === "DELETE" && !policy.allow_delete) throw new Error("Blocked by Dokimos test isolation policy: disallowed DELETE");
  }
}
const origFetch = globalThis.fetch;
if (typeof origFetch === "function") {
  globalThis.fetch = async function(input, init) {
    const raw = typeof input === "string" ? input : input instanceof URL ? input.href : input?.url;
    checkRequest(raw, init?.method || (typeof input === "object" && input && "method" in input ? input.method : "GET"));
    return origFetch.call(this, input, init);
  };
}
for (const [mod, proto] of [[http, "http:"], [https, "https:"]]) {
  for (const fn of ["request", "get"]) {
    const orig = mod[fn];
    mod[fn] = function(a, b, c) {
      const isUrl = typeof a === "string" || a instanceof URL;
      const raw = isUrl ? String(a) : (a?.protocol || proto) + "//" + (a?.hostname || a?.host || "localhost") + (a?.port ? ":" + a.port : "") + (a?.path || "/");
      const method = isUrl ? (b && typeof b === "object" && b.method ? b.method : "GET") : (a?.method || "GET");
      checkRequest(raw, method);
      return orig.call(this, a, b, c);
    };
  }
}
`;

export function buildTestPolicy(workspace: string, allowWrites: boolean): IsolationPolicy {
  const cfg = loadConfig(join(workspace, ".dokimos/config.toml"), { safe: true });
  if (allowWrites) {
    if (/prod(?:uction)?(?:[^a-z]|$)/i.test(cfg.app.base_url))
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
  return full;
}

function safeEnvironment(policy: IsolationPolicy, preloadUrl: string) {
  const env: Record<string, string> = {};
  for (const key of SAFE_ENV_KEYS) if (process.env[key]) env[key] = process.env[key];
  env.BASE_URL = policy.base_origin;
  env.DOKIMOS_TEST_POLICY = JSON.stringify(policy);
  env.PLAYWRIGHT_TRACE = "off";
  env.PLAYWRIGHT_VIDEO = "off";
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
        timeout: { type: "string" },
      },
    });
    if (!spec || extra.length) throw new Error();
    const timeoutSec = values.timeout ? Number(values.timeout) : 30;
    if (!Number.isInteger(timeoutSec) || timeoutSec < 1 || timeoutSec > 120) throw new Error();
    return { spec, allowWrites: !!values["allow-writes"], timeoutMs: timeoutSec * 1000 };
  } catch {
    throw new Error("Use run-tests <spec-file> [--allow-writes] [--timeout 1..120].");
  }
}

function runChild(target: string, cwd: string, env: Record<string, string>, timeoutMs: number) {
  return new Promise<{ status: number | null; output: string; timedOut: boolean }>((resolveRun) => {
    const child = spawn(process.execPath, ["--test", target], {
      cwd,
      env,
      stdio: ["ignore", "pipe", "pipe"],
    });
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
    child.on("close", (code) => {
      clearTimeout(timer);
      resolveRun({ status: code, output: Buffer.concat(chunks).toString("utf8"), timedOut });
    });
    child.on("error", () => {
      clearTimeout(timer);
      resolveRun({ status: 1, output: Buffer.concat(chunks).toString("utf8"), timedOut });
    });
  });
}

export async function runIsolatedTests(args: string[], workspace = process.cwd()) {
  const { spec, allowWrites, timeoutMs } = parseRunnerArgs(args);
  const policy = buildTestPolicy(workspace, allowWrites);
  const target = resolveSpec(workspace, spec);
  const dir = mkdtempSync(join(tmpdir(), "dokimos-test-iso-"));
  const preload = join(dir, "preload.mjs");
  try {
    writeFileSync(preload, preloadScript, { mode: 0o600 });
    const env = safeEnvironment(policy, pathToFileURL(preload).href);
    const {
      status: code,
      output,
      timedOut,
    } = await runChild(target, realpathSync(workspace), env, timeoutMs);
    const sanitized = sanitizeDiagnostic(output, 6000);
    const status = timedOut ? "TIMEOUT" : code === 0 ? "PASS" : "FAIL";
    return {
      ok: status === "PASS",
      status,
      exitCode: code ?? 1,
      output: `run-tests ${status} (writes=${allowWrites ? "policy" : "blocked"})\n${fence(sanitized || "(no output)")}`,
    };
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
