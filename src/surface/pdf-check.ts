import { type ChildProcess, spawn } from "node:child_process";
import { on } from "node:events";
import { closeSync, fstatSync, statSync } from "node:fs";
import { isAbsolute } from "node:path";
import { Readable } from "node:stream";
import { openRegular, readBounded } from "../core/files.ts";
import { memfdCreate, writeProcessFilter } from "../core/linux.ts";
import { bwrapCommand } from "../core/sandbox.ts";
import { printable } from "../core/sanitize.ts";

const inputLimit = 5 * 1024 * 1024,
  outputLimit = 256 * 1024;
type Rule = { page: number; prefix: string; expected: string };
type Request = { path: string; limit?: number; rule?: Rule };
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
function matches(bytes: Buffer, { prefix, expected }: Rule) {
  const text = new TextDecoder("utf8", { fatal: true }).decode(bytes).replace(/\r\n?/g, "\n");
  const start = text.indexOf(prefix);
  if (text.includes("\ufffd") || start < 0 || start !== text.lastIndexOf(prefix)) return false;
  const lines = text.split("\n");
  return lines.some((line, i) => line === `${prefix} ${expected}` && !lines[i + 1]?.trim());
}
async function checkPdf({ path, rule, limit = 20 }: Request, { run = sandboxWorker }: { run?: Worker } = {}) {
  let result = "";
  try {
    const deadline = performance.now() + 5000;
    if (!Number.isInteger(limit) || limit < 1 || limit > 100) return "BLOCKED";
    const data = snapshot(path);
    if (!data) return "BLOCKED over-limit (5 MiB)";
    const info = await run(data, null, outputLimit, deadline);
    if (info.length > outputLimit || performance.now() > deadline) return "BLOCKED";
    const pages = count(info);
    result = `pages=${pages} `;
    if (pages > limit) return `${result}BLOCKED over-limit`;
    if (!rule) return result.trim();
    const { page } = rule;
    if (!Number.isInteger(page) || page < 1 || page > pages) return `${result}BLOCKED`;
    const remaining = outputLimit - info.length;
    const text = await run(data, page, remaining, deadline);
    if (text.length <= remaining && performance.now() <= deadline && matches(text, rule))
      return `${result}MATCH`;
  } catch {}
  return `${result}BLOCKED`;
}

async function* hidden(signal: AbortSignal) {
  const bytes: number[] = [];
  for await (const [chunk] of on(process.stdin, "data", { signal, close: ["end", "close"] })) {
    for (const byte of chunk as Buffer) {
      if (byte === 3 || byte === 4) throw new Error();
      if (byte === 10 || byte === 13) {
        const line = new TextDecoder("utf8", { fatal: true }).decode(Buffer.from(bytes));
        if (line !== "" && !printable(line)) throw new Error();
        bytes.length = 0;
        yield line;
      } else if (byte === 127 || byte === 8) bytes.pop();
      else if (bytes.push(byte) >= 4095) throw new Error();
    }
  }
}
async function inputs(lines: AsyncGenerator<string>): Promise<Request> {
  async function ask(prompt: string) {
    process.stdout.write(`${prompt} `);
    const answer = await lines.next();
    process.stdout.write("\n");
    if (answer.done) throw new Error();
    return answer.value;
  }
  const path = await ask("Absolute PDF path (input hidden)");
  const max = (await ask("Maximum document pages (1–100, Enter for 20)")) || "20";
  if (!/^\d+$/.test(max)) throw new Error();
  const limit = Number(max);
  const number = await ask("Page to check, or press Enter for count only");
  if (!number) return { path, limit };
  const confirm = await ask(
    "Verified single column and a complete one-line label with no continuation? Type yes",
  );
  if (confirm !== "yes") return { path, limit };
  const prefix = await ask("Label including punctuation, without the separating space");
  const expected = await ask("Exact expected text after one space");
  if (
    !/^\d+$/.test(number) ||
    [prefix, expected].some((value) => !value || value.trim() !== value || value.includes("  "))
  )
    throw new Error();
  return { path, limit, rule: { prefix, expected, page: Number(number) } };
}
async function prompt() {
  const tty = process.stdin;
  const before = tty.isRaw;
  const cancel = new AbortController();
  const abort = () => cancel.abort();
  const signals = ["SIGHUP", "SIGTERM", "SIGINT"] as const;
  const lines = hidden(cancel.signal);
  for (const signal of signals) process.once(signal, abort);
  try {
    tty.setRawMode(true);
    if (!tty.isRaw) throw new Error();
    return await inputs(lines);
  } finally {
    tty.pause();
    tty.setRawMode(before);
    for (const signal of signals) process.off(signal, abort);
    await lines.return(undefined);
  }
}
export async function pdfCheck(
  args: string[],
  deps?: { run?: Worker; build?: typeof bwrapCommand },
): Promise<string> {
  let result = "BLOCKED";
  try {
    if (!args.length && process.stdin.isTTY && process.stdout.isTTY) {
      const run =
        deps?.run ??
        (deps?.build
          ? (data, page, limit, deadline) => sandboxWorker(data, page, limit, deadline, deps.build)
          : sandboxWorker);
      result = await checkPdf(await prompt(), { run });
    }
  } catch {}
  if (result.includes("BLOCKED")) throw new Error(result);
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
