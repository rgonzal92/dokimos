import { spawnSync } from "node:child_process";
import { accessSync, constants, existsSync, realpathSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, isAbsolute, join } from "node:path";
import { bubblewrap } from "./sandbox.ts";
import { mask } from "./sanitize.ts";

type Tool = "acli" | "glab";
export type Runner = (args: string[], timeoutMs: number) => string;
export function installed(tool: Tool) {
  for (const dir of (process.env.PATH ?? "").split(":")) {
    if (!isAbsolute(dir)) continue;
    try {
      const path = realpathSync(join(dir, tool));
      if (path.startsWith(`${process.cwd()}/`)) continue;
      const info = statSync(path);
      if (!info.isFile() || info.mode & 0o022 || ![0, process.getuid?.()].includes(info.uid)) continue;
      accessSync(path, constants.X_OK);
      return path;
    } catch {}
  }
}
const binds = [
  "/usr/lib",
  "/usr/lib64",
  "/lib",
  "/lib64",
  "/bin/sh",
  "/etc/ssl/certs",
  "/etc/ssl/cert.pem",
  "/etc/ca-certificates",
  "/usr/share/ca-certificates",
  "/usr/local/share/ca-certificates",
  "/etc/pki",
  "/etc/resolv.conf",
  "/etc/nsswitch.conf",
  "/etc/hosts",
  "/etc/localtime",
];
const quiet = {
  NO_PROMPT: "1",
  GLAB_CHECK_UPDATE: "false",
  GLAB_SEND_TELEMETRY: "false",
  GLAB_ENABLE_CI_AUTOLOGIN: "false",
};
const proxyKeys = ["HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy"];
function safePath(raw: string | undefined, kind: "file" | "dir" | "socket", ownerUid?: number) {
  if (!raw || !isAbsolute(raw)) return "";
  try {
    const real = realpathSync(raw);
    if (real.startsWith(`${process.cwd()}/`)) return "";
    const info = statSync(real);
    const ok = kind === "file" ? info.isFile() : kind === "dir" ? info.isDirectory() : info.isSocket();
    return ok && (ownerUid === undefined || info.uid === ownerUid) ? real : "";
  } catch {
    return "";
  }
}
function dbusSocket() {
  const uid = process.getuid?.();
  if (uid === undefined) return "";
  const match = /^unix:path=([^,;\s]+)(?:,|$)/.exec(process.env.DBUS_SESSION_BUS_ADDRESS ?? "");
  return safePath(match?.[1] ?? `/run/user/${uid}/bus`, "socket", uid);
}
function proxyEnv() {
  const out: Record<string, string> = {};
  for (const key of proxyKeys) {
    const value = process.env[key];
    if (value && value.length <= 512 && !/[\r\n\0]/.test(value)) out[key] = value;
  }
  return out;
}
function extraTls() {
  const flags: string[] = [];
  const env: Record<string, string> = {};
  const certFile = safePath(process.env.SSL_CERT_FILE, "file");
  if (certFile) {
    flags.push("--ro-bind", certFile, "/etc/ssl/dokimos-ca.pem");
    env.SSL_CERT_FILE = "/etc/ssl/dokimos-ca.pem";
  }
  const certDir = safePath(process.env.SSL_CERT_DIR, "dir");
  if (certDir) {
    flags.push("--ro-bind", certDir, "/etc/ssl/dokimos-certs");
    env.SSL_CERT_DIR = "/etc/ssl/dokimos-certs";
  }
  return { flags, env };
}
function mounts(tool: Tool, path: string) {
  const flags = binds
    .filter((name) => existsSync(name))
    .flatMap((name) => ["--ro-bind", realpathSync(name), name]);
  const names = tool === "glab" ? ["glab-cli"] : ["acli", "atlassian"];
  for (const name of names) {
    const dir = join(homedir(), ".config", name);
    if (!existsSync(dir)) continue;
    if (realpathSync(dir) !== dir || dir.startsWith(`${process.cwd()}/`) || !statSync(dir).isDirectory())
      throw new Error("Unsafe config path.");
    flags.push("--ro-bind", dir, `/home/client/.config/${name}`);
  }
  return [...flags, "--ro-bind", path, `/bin/${tool}`];
}

function command(tool: Tool, path: string, args: string[]) {
  const tls = extraTls();
  const sock = tool === "acli" ? dbusSocket() : "";
  const env: Record<string, string> = {
    HOME: "/home/client",
    PATH: "/bin",
    XDG_CONFIG_HOME: "/home/client/.config",
    ...proxyEnv(),
    ...tls.env,
    ...(sock ? { DBUS_SESSION_BUS_ADDRESS: `unix:path=${sock}` } : {}),
    ...(tool === "glab" ? quiet : {}),
  };
  const sockFlags = sock ? ["--dir", dirname(sock), "--bind", sock, sock] : [];
  const flags = Object.entries(env).flatMap(([key, value]) => ["--setenv", key, value]);
  return [
    "--proc",
    "/proc",
    "--dev",
    "/dev",
    "--dir",
    "/home/client/.config",
    ...mounts(tool, path),
    ...tls.flags,
    ...sockFlags,
    ...flags,
    "--remount-ro",
    "/",
    "--",
    `/bin/${tool}`,
    ...args,
  ];
}
const stderrHost =
  /\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:net|com|org|io|dev|app|cloud|gov|edu|local|internal|invalid|test|corp|lan)\b(?::\d+)?/gi;
const stderrUser = /\b(?:user(?:name)?|account|email)\s*[:=]\s*[^\s,;]+/gi;
const stderrHome = /(?:\/(?:home|Users)\/[^\s"'/:]+|[A-Za-z]:\\Users\\[^\s"'\\]+)/g;
function redactStderr(stderr: Buffer | string) {
  const text = typeof stderr === "string" ? stderr : stderr.toString("utf8", 0, 4096);
  const first =
    text
      .split(/\r?\n/)
      .map((line) => line.trim())
      .find(Boolean) ?? "";
  if (!first) return "";
  return mask(first)
    .replace(/https?:\/\/[^\s"'<>]+/gi, "[redacted]")
    .replace(/\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b/gi, "[redacted]")
    .replace(stderrHost, "[redacted]")
    .replace(stderrUser, "user=[redacted]")
    .replace(stderrHome, "~")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 140);
}
function diagnostic(stderr: Buffer) {
  const text = stderr.toString("utf8", 0, 8192);
  if (/^bwrap:/m.test(text)) return "ACLI_SANDBOX";
  if (/read[ -]only file ?system|\bEROFS\b/i.test(text)) return "ACLI_READONLY";
  if (/keyring|secret service|org\.freedesktop\.secrets|d-bus/i.test(text)) return "ACLI_KEYRING";
  if (/failed to output command result in json format/i.test(text)) return "ACLI_OUTPUT";
  if (/unauthorized|forbidden|not authenticated|authentication failed|\bHTTP[ /\d.]* (401|403)\b/i.test(text))
    return "ACLI_AUTH";
  if (
    /no such host|network is unreachable|connection (refused|reset)|dial tcp|i\/o timeout|temporary failure in name resolution|x509:|certificate|tls:/i.test(
      text,
    )
  )
    return "ACLI_NETWORK";
  return "ACLI_FAILED";
}
export type AcliCode = ReturnType<typeof diagnostic>;
function failed(
  code: AcliCode | "FAILED",
  extra: { exitCode?: number; detail?: string; stdout?: string } = {},
) {
  return Object.assign(new Error("Command failed."), { code, ...extra });
}
function decodeStdout(buf: Buffer) {
  if (!buf.length || buf.length > 4 * 1024 * 1024) return undefined;
  try {
    return new TextDecoder("utf8", { fatal: true }).decode(buf);
  } catch {
    return undefined;
  }
}
function acliFailure(proc: { status: number | null; stdout: Buffer; stderr: Buffer }) {
  const code = diagnostic(proc.stderr);
  const recoverable = code === "ACLI_OUTPUT" || code === "ACLI_FAILED";
  return failed(code, {
    exitCode: proc.status ?? -1,
    detail: redactStderr(proc.stderr),
    stdout: recoverable ? decodeStdout(proc.stdout) : undefined,
  });
}
function invocation(tool: Tool, path: string, args: string[]) {
  try {
    const [binary, ...isolation] = bubblewrap({ network: true });
    return { binary, flags: [...isolation, ...command(tool, path, args)] };
  } catch (e) {
    if (tool === "acli") throw failed("ACLI_SANDBOX");
    throw e;
  }
}
export function sandboxed(tool: Tool): Runner {
  return (args, timeoutMs) => {
    const path = installed(tool);
    if (!path) throw Object.assign(new Error("Missing command."), { code: "ENOENT" });
    const { binary, flags } = invocation(tool, path, args);
    const proc = spawnSync(binary, flags, {
      cwd: "/",
      env: {},
      stdio: ["ignore", "pipe", tool === "acli" ? "pipe" : "ignore"],
      timeout: Math.max(1, Math.floor(timeoutMs)),
      killSignal: "SIGKILL",
      maxBuffer: 4 * 1024 * 1024,
    });
    if (proc.error) throw proc.error;
    if (proc.status !== 0) throw tool === "acli" ? acliFailure(proc) : failed("FAILED");
    return new TextDecoder("utf8", { fatal: true }).decode(proc.stdout);
  };
}
