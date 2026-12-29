// Run in a dedicated Node process. Only the ticket command sees the synthetic runner.
import assert from "node:assert/strict";
import { hash } from "node:crypto";
import fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { homedir } from "node:os";
import { join, resolve } from "node:path";

const site = "https://jira.example.test";
const jira = {
  project_key: "QA",
  acceptance_criteria_field: "customfield_10000",
  trusted_criteria_site: site,
  trusted_criteria: ["customfield_10000"],
  strict_confirmation: false,
  ticket_timeout_seconds: 90,
  auth_timeout_seconds: 5,
};
const root = "QA-1";
const question = ["--question", "Require a carrier?"];
const attachment = {
  id: "7",
  self: `${site}/rest/api/3/attachment/7`,
  filename: "a.png",
  mimeType: "image/png",
  size: 10,
};
// Count successful file syncs and time flock from the first observed stat through close.
const held = new Map<number, number>();
let writes = 0,
  lockMs = 0;
const { fstatSync, fsyncSync, closeSync } = fs;
fs.fstatSync = new Proxy(fstatSync, {
  apply(target, self, args) {
    const info = Reflect.apply(target, self, args);
    const fd = args[0];
    if (
      info.isFile() &&
      !held.has(fd) &&
      fs.readFileSync(`/proc/self/fdinfo/${fd}`, "utf8").includes("FLOCK")
    )
      held.set(fd, performance.now());
    return info;
  },
});
fs.closeSync = (fd) => {
  const start = held.get(fd);
  closeSync(fd);
  if (start !== undefined) {
    lockMs += performance.now() - start;
    held.delete(fd);
  }
};
fs.fsyncSync = (fd) => {
  fsyncSync(fd);
  if (fstatSync(fd).isFile()) writes++;
};
syncBuiltinESMExports();

const baseline = process.argv[3] === "baseline";
const source = resolve(process.argv[2] ?? ".", "src/surface/ticket.ts");
type TicketCommand = typeof import("../src/surface/ticket.ts").ticket;

async function sample(ticket: TicketCommand, kind: string, workspace: string) {
  const metrics = { commands: 0, calls: 0, bytes: 0, elapsed: 0 };
  const calls: string[] = [];
  let overlap = false;
  let second: Promise<string> | undefined;
  const edited = kind === "drift" || kind === "saved";
  const investigate = kind === "denial" || kind === "saved" || kind === "overlap";
  writes = lockMs = 0;
  function run(args: string[]) {
    const command = args.slice(2, 4).join(" ");
    calls.push(command);
    if (command === "comment list") return "[]";
    if (command === "attachment list") return JSON.stringify([attachment]);
    if (command === "view QA-2") throw Error("denied");
    if (kind === "overlap" && calls.length === 1) {
      second = read(root, "--question", "Check number?");
      // The synchronous runner must receive the other question before this one returns.
      overlap = calls[1] === "view QA-1";
      Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 10);
    }
    const fields = {
      attachment: kind === "metadata" ? [attachment] : undefined,
      issuelinks: kind === "denial" ? [{ outwardIssue: { key: "QA-2" } }] : undefined,
      description: edited
        ? (calls.length === 1 ? "first " : "edited ") +
          "a".repeat(7000) +
          (calls.length === 1 ? "old end" : "new end")
        : undefined,
      summary: "Count orders",
      customfield_10000: "Require a carrier.",
      comment: { total: Number(kind === "partial" || kind === "invalid"), comments: [] },
    };
    return JSON.stringify({
      key: root,
      self: kind === "invalid" ? "" : `${site}/rest/api/3/issue/${root}`,
      fields,
    });
  }
  async function read(...args: string[]) {
    metrics.commands++;
    const text = await ticket(args, "", { jira, workspace, run }).catch((e: Error) => e.message);
    metrics.bytes += Buffer.byteLength(text);
    return text;
  }
  const start = performance.now();
  function after(page: string) {
    const id = /Use --after ((?:v2-)?[a-f0-9]{24})/.exec(page)?.[1];
    assert.ok(id, page);
    return ["--after", id];
  }
  const view = "view QA-1";
  const expected = [view];
  if (kind === "metadata") {
    const gap = await read(root, ...question, "--site", site, "--attachment", "7");
    assert.match(gap, /No approved content reader/);
    expected.push("attachment list");
  } else if (investigate) {
    const cursor = after(await read(root, ...question));
    if (kind === "denial") {
      const linked = ["QA-2", ...question, ...cursor];
      assert.match(await read(...linked), /access denied/);
      assert.match(await read(...linked), /Already checked/);
      expected.push("view QA-2");
    } else if (kind === "saved") {
      assert.match(await read(root, ...question, ...cursor, "--page", "2"), /old end/);
    } else {
      assert.ok(second);
      assert.equal(overlap, !baseline);
      if (baseline) assert.match(await second, /investigation storage/);
      else {
        expected.push(view);
        const other = after(await second);
        assert.notDeepEqual(other, cursor);
        assert.equal(await read(root, "--question", "Check number?", ...other, "--done"), "");
      }
    }
    assert.equal(await read(root, ...question, ...cursor, "--done"), "");
    assert.ok(lockMs > 0 && writes > 0);
  } else {
    const page = await read(root);
    assert.match(page, /Count orders/);
    assert.equal(page.includes("Approved"), kind !== "invalid");
    assert.equal(page.includes("Comments omitted"), kind === "partial" || kind === "invalid");
    if (kind === "partial" || (baseline && kind === "invalid")) expected.push("comment list");
    if (kind === "drift") {
      assert.match(page, /first /);
      assert.match(await read(root, "--page", "2"), /new end/);
      expected.push(view);
    }
  }
  metrics.elapsed = performance.now() - start;
  metrics.calls = calls.length;
  assert.deepEqual(calls, expected);
  assert.equal(held.size, 0);
  return { ...metrics, lockMs, writes };
}

function percentiles(values: number[]) {
  values.sort((a, b) => a - b);
  return [0.5, 0.95].map((p) => {
    const value = values[Math.ceil(values.length * p) - 1];
    assert.ok(value !== undefined);
    return Number(value.toFixed(3));
  });
}
const home = fs.mkdtempSync("/tmp/jira-benchmark-");
try {
  process.env.HOME = home;
  assert.equal(homedir(), home);
  const storage = join(home, ".local/share/dokimos");
  fs.mkdirSync(storage, { recursive: true, mode: 0o700 });
  fs.writeFileSync(join(storage, "jira.allow"), hash("sha256", `jira ${site} QA attachments`), {
    mode: 0o600,
    flag: "wx",
  });

  const { ticket }: { ticket: TicketCommand } = await import(source);
  for (const kind of ["complete", "partial", "invalid", "drift", "saved", "denial", "overlap", "metadata"]) {
    await sample(ticket, kind, kind);
    const rows = [];
    for (let i = 0; i < 21; i++) rows.push(await sample(ticket, kind, kind + i));
    assert.ok(rows[0]);
    const { commands, calls, bytes, writes } = rows[0];
    for (const row of rows)
      assert.deepEqual([row.commands, row.calls, row.bytes, row.writes], [commands, calls, bytes, writes]);
    console.log(
      JSON.stringify({
        kind,
        commands,
        calls,
        bytes,
        writes,
        ms: percentiles(rows.map((row) => row.elapsed)),
        lockMs: percentiles(rows.map((row) => row.lockMs)),
      }),
    );
  }
} finally {
  fs.rmSync(home, { recursive: true });
}
