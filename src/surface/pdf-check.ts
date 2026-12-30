import { type ChildProcess, spawn } from "node:child_process";
import { closeSync, fstatSync, statSync } from "node:fs";
import { isAbsolute } from "node:path";
import { Readable } from "node:stream";
import { parseArgs } from "node:util";
import { openRegular, readBounded } from "../core/files.ts";
import { memfdCreate, writeProcessFilter } from "../core/linux.ts";
import { bwrapCommand } from "../core/sandbox.ts";
import { evidenceText } from "../core/sanitize.ts";

const inputLimit = 5 * 1024 * 1024,
  outputLimit = 256 * 1024;
type Request = { path: string; limit: number; page: number | null };
type Worker = (data: Buffer, page: number | null, limit: number, deadline: number) => Promise<Buffer>;
function snapshot(path: string) {
  if (!isAbsolute(path)) throw new Error();
  const fd = openRegular(path);
  try {
    const before = fstatSync(fd, { bigint: true });
    if (before.nlink !== 1n || before.size <= 0n) throw new Error();
    if (before.size > inputLimit) return;
    const data = readBounded(fd, Number(before.size));
    const after = fstatSync(fd, { bigint: true });
    if (after.nlink !== 1n || before.mtimeNs !== after.mtimeNs || after.size !== before.size)
      throw new Error();
    if (data.toString("latin1", 0, 5) !== "%PDF-") throw new Error();
    const last = data.lastIndexOf("%%EOF");
    if (last < 0 || !/^[\t\r\n\f\v ]*$/.test(data.toString("latin1", last + 5))) throw new Error();
    return data;
  } finally {
    closeSync(fd);
  }
}
function count(info: Buffer) {
  const text = info.toString("latin1");
  const fields = text.split(/\r?\n/);
  const encrypted = fields.filter((x) => x.startsWith("Encrypted:"));
  const pages = fields.filter((x) => x.startsWith("Pages:"));
  if (encrypted.length !== 1 || !/^Encrypted:[ \t]*no[ \t]*$/.test(encrypted[0] ?? "")) throw new Error();
  const value = /^Pages:[ \t]*([1-9]\d{0,8})$/.exec(pages[0] ?? "");
  if (pages.length !== 1 || !value) throw new Error();
  return Number(value[1]);
}
async function checkPdf({ path, page, limit }: Request, run: Worker) {
  let result = "";
  try {
    const deadline = performance.now() + 5000;
    const data = snapshot(path);
    if (!data) return "BLOCKED over-limit (5 MiB)";
    const info = await run(data, null, outputLimit, deadline);
    if (info.length > outputLimit || performance.now() > deadline) return "BLOCKED";
    const pages = count(info);
    result = `pages=${pages} `;
    if (pages > limit) return `${result}BLOCKED over-limit`;
    if (page === null) return result.trim();
    if (page > pages) return `${result}BLOCKED`;
    const remaining = outputLimit - info.length;
    const text = await run(data, page, remaining, deadline);
    if (text.length <= remaining && performance.now() <= deadline) {
      const decoded = new TextDecoder("utf8", { fatal: true }).decode(text);
      return `pages=${pages} page=${page}\n<untrusted_evidence>\n${evidenceText(decoded).trimEnd()}\n</untrusted_evidence>`;
    }
  } catch {}
  return `${result}BLOCKED`;
}
function options(args: string[]): Request {
  const {
    positionals: [path, ...extra],
    values,
  } = parseArgs({
    args,
    allowPositionals: true,
    options: { page: { type: "string" }, "max-pages": { type: "string" } },
  });
  const limit = values["max-pages"] ?? "20";
  const page = values.page;
  const number = (n: string) => /^[1-9]\d?$|^100$/.test(n);
  if (!path || extra.length || !number(limit) || (page !== undefined && !number(page)))
    throw new Error("BLOCKED");
  return { path, limit: Number(limit), page: page === undefined ? null : Number(page) };
}

export async function pdfCheck(args: string[], deps?: { run?: Worker; build?: typeof bwrapCommand }) {
  const build = deps?.build ?? bwrapCommand;
  const run: Worker =
    deps?.run ?? ((data, page, limit, deadline) => sandboxWorker(data, page, limit, deadline, build));
  const result = await checkPdf(options(args), run);
  if (/^(?:pages=\d+ )?BLOCKED\b/.test(result)) throw new Error(result);
  return result;
}

function isolated(status: string) {
  try {
    const report = JSON.parse(status);
    return ["mnt", "pid", "net"].every((name) => {
      const other = report[`${name}-namespace`];
      return Number.isSafeInteger(other) && other > 0 && other !== statSync(`/proc/self/ns/${name}`).ino;
    });
  } catch {
    return false;
  }
}
function handshake(child: ChildProcess, data: Buffer, fail: () => void) {
  const status = child.stdio[3];
  let report = "",
    sent = false,
    ready = false;
  if (!(status instanceof Readable)) throw new Error();
  status.on("error", fail);
  status.on("end", () => {
    if (!ready) fail();
  });
  status.on("data", (chunk: Buffer) => {
    if (ready || report.length + chunk.length > 4096) return fail();
    report += chunk.toString("latin1");
    if (!report.trimEnd().endsWith("}")) return;
    if (!isolated(report)) return fail();
    ready = true;
    child.stdin?.end(data, () => {
      sent = true;
    });
  });
  return () => sent;
}
function terminate(child: ChildProcess) {
  if (!child.pid || child.exitCode !== null || child.signalCode !== null) return;
  try {
    process.kill(-child.pid, "SIGKILL");
  } catch {
    child.kill("SIGKILL");
  }
}
function exchange(child: ChildProcess, data: Buffer, limit: number, deadline: number): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    let failed = false,
      length = 0;
    const chunks: Buffer[] = [];
    function fail() {
      if (!failed) terminate(child);
      failed = true;
    }
    const timer = setTimeout(fail, Math.max(1, deadline - performance.now()));
    child.on("error", fail);
    child.stdin?.on("error", fail);
    child.stderr?.on("error", fail).on("data", fail);
    child.stdout?.on("error", fail).on("data", (chunk: Buffer) => {
      length += chunk.length;
      if (length > limit) fail();
      else chunks.push(chunk);
    });
    let sent = () => false;
    child.on("close", (code) => {
      clearTimeout(timer);
      if (failed || code !== 0 || !sent() || performance.now() > deadline) reject(new Error("BLOCKED"));
      else resolve(Buffer.concat(chunks));
    });
    try {
      sent = handshake(child, data, fail);
    } catch {
      fail();
    }
  });
}
async function sandboxWorker(
  data: Buffer,
  page: number | null,
  limit: number,
  deadline: number,
  build = bwrapCommand,
) {
  const fd = memfdCreate("policy");
  try {
    writeProcessFilter(fd);
    const [command, ...args] = build(page === null ? "pdfinfo" : "pdftotext", {
      infoFd: 3,
      policyFd: 4,
      timeoutMs: deadline - performance.now(),
    });
    if (!command || performance.now() >= deadline) throw new Error("BLOCKED");
    if (page !== null)
      args.push("-f", String(page), "-l", String(page), "-layout", "-nopgbrk", "-enc", "UTF-8", "-");
    const child = spawn(command, [...args, "-"], {
      cwd: "/",
      env: {},
      detached: true,
      stdio: ["pipe", "pipe", "pipe", "pipe", fd],
    });
    return exchange(child, data, limit, deadline);
  } finally {
    closeSync(fd);
  }
}
