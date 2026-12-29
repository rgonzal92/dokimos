import { spawn } from "node:child_process";
import { hash } from "node:crypto";
import fs, { closeSync, openSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { expect, onTestFinished, test, vi } from "vitest";
import { personalStorage } from "../src/core/files.ts";
import { flock } from "../src/core/linux.ts";
import { ticket } from "../src/surface/ticket.ts";

const jira = {
  project_key: "QA",
  acceptance_criteria_field: "",
  trusted_criteria_site: "",
  trusted_criteria: [],
  strict_confirmation: false,
  ticket_timeout_seconds: 90,
  auth_timeout_seconds: 5,
};
const question = ["--question", "Require a carrier?"];
const root = ["QA-1", ...question];
const reply = (key: string) =>
  JSON.stringify({
    key,
    self: `https://jira.example.test/rest/api/3/issue/${key}`,
    fields: {
      summary: "Count orders",
      description: "a".repeat(7000),
      issuelinks: ["QA-2", "QA-3"].map((key) => ({ outwardIssue: { key } })),
    },
  });
const after = (text: string) => ["--after", /Use --after (v2-[0-9a-f]{24})/.exec(text)?.[1] ?? ""];
function options(workspace: string) {
  return { workspace, jira, now: () => 1000, run: vi.fn((args: string[]) => reply(args[3] ?? "")) };
}
function worker(workspace: string, args = root, stop = "read") {
  const gate = join(personalStorage(true), workspace);
  const script = `
import fs from "node:fs";
import { ticket } from "./src/surface/ticket.ts";
const { args, workspace, jira, gate, issue, stop } = JSON.parse(process.argv[1]);
function pause(stage) {
  if (stage !== stop) return;
  console.log("waiting");
  const wait = new Int32Array(new SharedArrayBuffer(4));
  while (!fs.existsSync(gate)) Atomics.wait(wait, 0, 0, 10);
}
function clock() {
  pause("dispatch");
  return 0;
}
function run() {
  pause("read");
  return issue;
}
let saves = 0;
const publication = {
  ...fs,
  renameSync(from, to) {
    saves++;
    if (saves === 2) pause("before rename");
    fs.renameSync(from, to);
    if (saves === 2) pause("after rename");
  },
};
try {
  const result = await ticket(args, "", { workspace, jira, now: () => 1000, run, clock, publication });
  pause("reply");
  console.log(result);
} catch (error) {
  console.log(error.message);
}
`;
  const child = spawn(
    process.execPath,
    [
      "--input-type=module",
      "-e",
      script,
      JSON.stringify({ args, workspace, jira, gate, stop, issue: reply(args[0] ?? "") }),
    ],
    { timeout: 10000 },
  );
  onTestFinished(() => {
    child.kill("SIGKILL");
  });
  let out = "";
  child.stdout.on("data", (part) => {
    out += part;
  });
  child.stderr.on("data", (part) => {
    out += part;
  });
  const result = new Promise<string>((resolve) => child.on("close", () => resolve(out)));
  const ready = () => vi.waitFor(() => expect(out).toContain("waiting"), { timeout: 3000 });
  return { ready, result, release: () => writeFileSync(gate, ""), kill: () => child.kill("SIGKILL") };
}
test("an independent question completes while another worker waits for Jira", async () => {
  const ports = options("independent");
  const slow = worker(ports.workspace);
  await slow.ready();
  const first = await ticket(root, "", ports);
  slow.release();
  const second = await slow.result;
  expect(after(first)).not.toEqual(after(second));
  for (const page of [first, second])
    expect(await ticket([...root, ...after(page), "--done"], "", ports)).toBe("");
});

test("a blocked completion returns no evidence, spends the key and explains how to close", async () => {
  const ports = options("busy");
  const cursor = after(await ticket(root, "", ports));
  const linked = ["QA-2", ...question, ...cursor];
  const slow = worker(ports.workspace, linked);
  await slow.ready();
  const fd = openSync(join(personalStorage(true), `jira-v2-${hash("sha256", ports.workspace)}.lock`), "r+");
  try {
    flock(fd, { nonblocking: true });
    slow.release();
    const message = await slow.result;
    expect(message).toMatch(/busy.*--done/);
    expect(message).not.toContain("Count orders");
  } finally {
    closeSync(fd);
  }
  await expect(ticket(linked, "", ports)).rejects.toThrow("--done");
  await expect(ticket(["QA-3", ...question, ...cursor], "", ports)).rejects.toThrow("--done");
  expect(ports.run).toHaveBeenCalledTimes(1);
});
test.each(["cancel", "kill", "expire"])(
  "a pending read cannot replay or revive a question after %s",
  async (mode) => {
    const ports = options(mode);
    const cursor = after(await ticket(root, "", ports));
    const follow = ["QA-2", ...question, ...cursor];
    const slow = worker(mode, follow);
    await slow.ready();
    if (mode === "kill") {
      slow.kill();
      await slow.result;
    }
    await expect(ticket(follow, "", ports)).rejects.toThrow("--done");
    await expect(ticket(["QA-3", ...question, ...cursor], "", ports)).rejects.toThrow("--done");
    expect(await ticket([...root, ...cursor, "--page", "2"], "", ports)).toContain("aaaa");
    const close = () => ticket([...root, ...cursor, "--done"], "", ports);
    if (mode === "expire") {
      ports.now = () => 901000;
      await expect(close()).rejects.toThrow("expired");
    } else expect(await close()).toContain("may still finish");
    if (mode !== "kill") {
      slow.release();
      const out = await slow.result;
      expect(out).toContain("expired or was closed");
      expect(out).not.toContain("Count orders");
    }
    await expect(close()).rejects.toThrow("expired");
    expect(ports.run).toHaveBeenCalledTimes(1);
  },
);
test("four pending roots refuse a fifth and concurrent completions preserve each other", async () => {
  const ports = options("barrier");
  const jobs = Array.from({ length: 4 }, () => worker(ports.workspace));
  await Promise.all(jobs.map((job) => job.ready()));
  await expect(ticket(root, "", ports)).rejects.toThrow("active question");
  expect(ports.run).not.toHaveBeenCalled();
  jobs[0]?.release();
  const pages = await Promise.all(jobs.map((job) => job.result));
  for (const reply of pages) expect(await ticket([...root, ...after(reply), "--done"], "", ports)).toBe("");
});
test("completion past the original deadline loses evidence even without intervening access", async () => {
  const ports = options("late");
  let now = 1000;
  ports.now = () => now;
  ports.run.mockImplementation(() => {
    now += 900000;
    return reply("QA-1");
  });
  await expect(ticket(root, "", ports)).rejects.toThrow("expired");
});
test.each(["dispatch", "before rename", "after rename", "reply"])(
  "a lost root at %s still occupies its slot until expiry",
  async (stage) => {
    const ports = options(stage);
    const other = after(await ticket(root, "", ports));
    const slow = worker(stage, root, stage);
    await slow.ready();
    slow.kill();
    await slow.result;
    expect(await ticket([...root, ...other, "--page", "2"], "", ports)).toContain("aaaa");
    ports.now = () => 900999;
    for (let i = 0; i < 2; i++) await ticket(root, "", ports);
    await expect(ticket(root, "", ports)).rejects.toThrow("active question");
    expect(await ticket([...root, ...other, "--done"], "", ports)).toBe("");
    await ticket(root, "", ports);
    await expect(ticket(root, "", ports)).rejects.toThrow("active question");
    ports.now = () => 901000;
    expect(await ticket(root, "", ports)).toContain("Count orders");
  },
);
test("handled failures charge elapsed time and remove undelivered failed roots", async () => {
  let elapsed = 0;
  const timeouts: number[] = [];
  const ports = {
    ...options("refund"),
    clock: () => elapsed,
    run: (args: string[], timeout: number) => {
      timeouts.push(timeout);
      elapsed += 1000;
      if (args[3] === "QA-2") throw Error("denied");
      return reply(args[3] ?? "");
    },
  };
  for (let i = 0; i < 4; i++)
    await expect(ticket(["QA-2", ...question], "", ports)).rejects.toThrow("access denied");
  const cursor = after(await ticket(root, "", ports));
  const next = (id: string) => ticket([id, ...question, ...cursor], "", ports);
  await expect(next("QA-2")).rejects.toThrow("access denied");
  await expect(next("QA-2")).rejects.toThrow("Already checked");
  expect(await next("QA-3")).toContain("Count orders");
  expect(timeouts).toEqual([30000, 30000, 30000, 30000, 30000, 29000, 29000]);
});

test("an empty site is unsafe without a reservation for the original key", async () => {
  const ports = options("unsafe-empty");
  const state = {
    question: "a".repeat(64),
    started: 1000,
    site: "",
    remaining: 4,
    ms: 0,
    eligible: { "QA-2": 1 },
    seen: { "QA-2": [0, ""] },
    pending: "a".repeat(32),
  };
  const path = join(personalStorage(true), `jira-v2-${hash("sha256", ports.workspace)}`);
  writeFileSync(path, JSON.stringify({ [`v2-${"a".repeat(24)}`]: state }), { mode: 0o600 });
  await expect(ticket(root, "", ports)).rejects.toThrow("private Jira");
  expect(ports.run).not.toHaveBeenCalled();
});

test.each(["file", "directory"])(
  "an uncertain completion after %s sync withholds results and prevents replay",
  async (kind) => {
    const ports = options(`completion-${kind}`);
    const cursor = after(await ticket(root, "", ports));
    const follow = ["QA-2", ...question, ...cursor];
    let syncs = 0;
    const publication = {
      ...fs,
      fsyncSync(fd: number) {
        if (fs.fstatSync(fd).isDirectory() === (kind === "directory") && ++syncs === 2)
          throw Error("disk failure");
        fs.fsyncSync(fd);
      },
    };
    await expect(ticket(follow, "", { ...ports, publication })).rejects.toThrow(/private Jira.*--done/);
    await expect(ticket(follow, "", ports)).rejects.toThrow("Already checked");
    expect(ports.run).toHaveBeenCalledTimes(2);
    expect(await ticket([...root, ...cursor, "--done"], "", ports)).toBe(
      kind === "file" ? "Question closed. An already sent Jira read may still finish." : "",
    );
  },
);
