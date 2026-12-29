import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { PNG } from "pngjs";
import { parse } from "valibot";
import { expect, onTestFinished, test } from "vitest";
import { outcome } from "../src/core/models.ts";
import { confirm, seed, update } from "../src/core/plan/index.ts";
import { connectLedger } from "../src/store/db.ts";
import { savePlan } from "../src/store/plans.ts";
import { prepareBatch, record } from "../src/store/report.ts";
import { discoveryCommand } from "./discovery-command.ts";

const entry = {
  id: "C1",
  obligation_ids: ["A"],
  status: "PLANNED",
  intent: "CHECK BEHAVIOR",
  priority: "P1",
  pages: ["/items"],
  source: "User this run",
  steps: "Open items",
  expected: "Submit visible",
};
const suggestion = { ...entry, id: "C2", status: "UNCONFIRMED" };
const answer = { id: "C2", source: entry.source, expected: entry.expected };
const obligations = ["A", "B"].map((id) => ({ id, origin: "ai", text: id }));

const orders = [
  { first: "C1", links: ["A"], union: ["A"] },
  { first: "C2", links: ["A"], union: ["A"] },
  { first: "C1", links: ["B", "A"], union: ["A", "B"] },
  { first: "C2", links: ["B", "A"], union: ["B", "A"] },
];
test.each(orders)("merges keep $first and the newer edit with links $links", ({ first, links, union }) => {
  const plan = seed("items", "/items", { pages: [] }, { build: "demo", now: 1 });
  const cases = [entry, { ...suggestion, obligation_ids: links }];
  if (first === "C2") cases.reverse();
  const input = { obligations: obligations.slice(0, union.length), cases, final: true };
  const run = { run_ids: ["one"], run_links: ["link"] };
  const merged = [{ id: first, obligation_ids: union, after_runs: 1, edited: true }];
  const edited = confirm({ ...update(plan, input), ...run }, [answer]);
  expect(edited.cases).toMatchObject(merged);
  const second = { ...entry, id: "C2", obligation_ids: links };
  const distinct = cases.map((c) => (c.id === "C2" ? { ...second, steps: "Open catalog" } : c));
  const saved = update(plan, { ...input, cases: distinct });
  expect(update({ ...saved, ...run }, { cases: [second] }).cases).toMatchObject(merged);
});

function workspace() {
  const cwd = mkdtempSync(join(tmpdir(), "merge-"));
  const dir = join(cwd, ".dokimos");
  mkdirSync(dir, { mode: 0o700 });
  writeFileSync(join(dir, "config.toml"), '[app]\nbase_url="https://app.test"\nrevision="abc"\n', {
    mode: 0o600,
  });
  const db = connectLedger(join(dir, "ledger.db"));
  onTestFinished(() => {
    db.close();
    rmSync(cwd, { recursive: true, force: true });
  });
  savePlan(db, seed("items", "/items", { pages: [] }, { build: "demo", now: 1 }));
  function cli(op: string, ...args: string[]) {
    const reply = discoveryCommand(cwd, ["plans", op, "items", ...args], {});
    expect(reply.status, reply.stderr).toBe(0);
    return reply.stdout;
  }
  return { cli, cwd, db };
}

test("save reports only merged IDs and leaves distinct wording and evidence separate", () => {
  const { cli } = workspace();
  const cases = [
    entry,
    { ...entry, id: "C2" },
    { ...entry, id: "C3", steps: "Open items." },
    { ...entry, id: "C4", proof: "Image" },
  ];
  const reply = cli("save", "--record", JSON.stringify({ obligations, cases }));
  expect(reply).toContain(
    '<untrusted_evidence>\n{"merged":[{"discarded":"C2","retained":"C1"}],"omitted":0}\n</untrusted_evidence>',
  );
  expect(cli("save", "--record", "{}")).not.toContain('"merged"');
});

function complete({ cwd, db }: ReturnType<typeof workspace>) {
  const append = (data: unknown) => record(db, "trial", data, { workspace: cwd });
  const attempt = { case: "C1", attempt: 1 };
  const { batch } = append([
    {
      ...attempt,
      kind: "decision",
      rule: "Current",
      note: "Verified",
      expected: entry.expected,
      source: entry.source,
      authorized: true,
      verified: true,
    },
    { ...attempt, kind: "batch", revision: "abc", record: "item1" },
  ]);
  const live = prepareBatch(db, cwd, batch);
  expect(live.claim(["check"])).toBe(true);
  const dir = ".dokimos/runs/trial";
  mkdirSync(join(cwd, dir), { recursive: true, mode: 0o700 });
  const screenshot_path = join(dir, "proof.png");
  writeFileSync(join(cwd, screenshot_path), PNG.sync.write(new PNG({ width: 1, height: 1 })), {
    mode: 0o600,
  });
  const { result } = parse(outcome, {
    result: {
      ok: true,
      steps_completed: 1,
      current_url: "",
      matched_route: "/items",
      screenshot_path,
      evidence: {
        console: 0,
        page: 0,
        http: 0,
        graphql_checked: 0,
        graphql_errors: 0,
        graphql_incomplete: 0,
      },
    },
  });
  if (!result) throw Error("Missing result");
  live.observe(result);
  append({
    ...attempt,
    kind: "assessment",
    batch,
    actual: entry.expected,
    decisive: true,
    conclusion: "match",
    viewed: true,
  });
}

test("a completed case reappears in the next batch after a matching suggestion is confirmed", () => {
  const env = workspace();
  const { cli } = env;
  const cases = [entry, suggestion];
  cli("save", "--record", JSON.stringify({ obligations: obligations.slice(0, 1), cases, final: true }));
  cli("start", "--run", "trial", "--cases", "C1");
  complete(env);
  const next = () => JSON.parse(cli("start", "--next-batch", "--emit-only").split("\n")[1] ?? "").selected;
  expect(next()).toEqual(["C2"]);
  const reply = cli("confirm", "--record", JSON.stringify([answer]));
  expect(reply).toContain('"merged":[{"discarded":"C2","retained":"C1"}]');
  expect(next()).toEqual(["C1"]);
}, 10000);

test("long merge reports keep whole pairs and count omitted IDs", () => {
  const { cli } = workspace();
  const cases = Array.from({ length: 60 }, (_, i) => ({ ...entry, id: String(i).padStart(64, "C") }));
  const reply = cli("save", "--record", JSON.stringify({ obligations, cases }));
  expect(reply).toContain("current Markdown");
  const line = reply.split("\n").find((line) => line.startsWith('{"merged":')) ?? "";
  expect(line.length).toBeLessThan(6000);
  const { merged, omitted } = JSON.parse(line);
  expect(omitted).toBeGreaterThan(0);
  expect(merged.length + omitted).toBe(59);
  expect(merged[0]).toEqual({ discarded: cases[1]?.id, retained: cases[0]?.id });
});
