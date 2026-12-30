import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { previous } from "../src/store/codemap/publish.ts";
import { connectLedger, write } from "../src/store/db.ts";
import { readRun } from "../src/store/report.ts";

const expected = "Show orders",
  key = "QA-42",
  self = "https://jira.example.test/rest/api/3/issue/QA-42";
const live = { key, self, fields: { summary: "Check /orders", description: expected } };
const script = `
import {registerHooks} from "node:module";
registerHooks({load(url,context,next) {
  if(!url.endsWith("/src/core/remote.ts")) return next(url,context);
  return {format:"module",shortCircuit:true,source:
    'export const installed = () => true, sandboxed = (tool) => () => {if(tool==="glab"){process.getBuiltinModule("fs").writeFileSync("Order.tsx",""); return "[]";}console.error("read"); return process.env.ISSUE;};'};
}});
await import(process.argv[1]);
`;
function scenario(pasted = false, extra = false) {
  const cwd = mkdtempSync(join(tmpdir(), "infer-"));
  const home = mkdtempSync(join(tmpdir(), "infer-home-"));
  onTestFinished(() => {
    rmSync(cwd, { recursive: true, force: true });
    rmSync(home, { recursive: true, force: true });
  });
  let issue = JSON.stringify(live);
  let requests = 0;
  function launch(...args: string[]) {
    return spawnSync(
      process.execPath,
      ["--input-type=module", "-e", script, resolve("src/surface/cli.ts"), ...args],
      { cwd, env: { HOME: home, PATH: process.env.PATH, ISSUE: issue }, encoding: "utf8" },
    );
  }
  function cli(...args: string[]) {
    const reply = launch(...args);
    expect(reply.status, reply.stderr).toBe(0);
    requests += reply.stderr.split("read\n").length - 1;
    return reply.stdout;
  }
  const read = () => requests;
  function respond(raw: string) {
    issue = raw;
    requests = 0;
  }
  const folder = join(cwd, ".dokimos");
  mkdirSync(folder, { mode: 0o700 });
  const settings = (strict = false, deployment = false) => {
    writeFileSync(
      join(folder, "config.toml"),
      `[app]
base_url="https://app.test"
[[repos]]
id="ui"
role="frontend"
root="."
[jira]
project_key="QA"
trusted_criteria_site="https://jira.example.test"
trusted_criteria=["section"]
strict_confirmation=${strict}
${deployment ? '[[gitlab.components]]\nhost="gitlab.example.test"\nproject="team/ui"\nenvironment="staging"\nid="ui"' : ""}
`,
      { mode: 0o600 },
    );
    cli("trust");
  };
  settings();
  const text = "return <h1>Orders</h1>";
  const path = join(cwd, "Order.tsx");
  writeFileSync(
    path,
    `export function Order(){\n${text}\n}\nexport const routes = [{path:"/orders",component: Order}]`,
  );
  const copy = join(cwd, "ticket.txt");
  if (pasted) writeFileSync(copy, JSON.stringify(live));
  cli("context", key, "--seed", "demo", ...(pasted ? ["--paste", `@${copy}`] : []));
  const row = {
    id: "C1",
    intent: "CHECK BEHAVIOR",
    priority: "P1",
    status: "UNCONFIRMED",
    steps: "Read the heading",
    pages: ["/orders"],
    expected,
    source: "suggestion",
    infer: true,
    code: { file: "ui:Order.tsx", line: 2, text },
    obligation_ids: ["A"],
  };
  cli(
    "plans",
    "save",
    "demo",
    "--record",
    JSON.stringify({
      obligations: [{ origin: "jira", text: expected, id: "A" }],
      cases: extra
        ? [
            row,
            {
              ...row,
              id: "C10",
              intent: "UNCONFIRMED",
              infer: false,
              api: { method: "POST", path: "/submit", status: 200 },
              accessibility: { required: "button-name", frames: ["#outer", "#inner"], region: "dialog" },
            },
          ]
        : [row],
      rest: [{ disposition: "uncovered", reason: "Later" }],
      final: true,
    }),
  );
  requests = 0;
  const start = (id: string, command = "test") =>
    cli("plans", "start", "demo", "--command", command, "--run", id);
  const stamp = () => previous(join(folder, "map.db"), true).stamp;
  function events(id: string) {
    const db = connectLedger(join(folder, "ledger.db"));
    try {
      return readRun(db, id);
    } finally {
      db.close();
    }
  }
  const stored = (id: string) => events(id)[0];
  const journal = (id: string) => stored(id)?.jira;
  const preview = () => cli("plans", "start", "demo", "--command", "test", "--emit-only");
  return {
    events,
    start,
    read,
    stamp,
    path,
    settings,
    journal,
    respond,
    stored,
    preview,
    cli,
    row,
    folder,
    launch,
  };
}
function message(text: string) {
  return JSON.parse(text.trim().split("\n").at(-2) ?? "");
}
test("inference removes only resolved questions from both the reply and the opening journal", () => {
  const { start, stored, preview, settings, read } = scenario(false, true);
  const other = [
    "Confirm the intent for C10",
    "Confirm the expected result for C10",
    "C10: confirm API POST /submit 200 for this run. Approve Live Effects separately.",
    "C10: confirm Accessibility button-name in #outer > #inner > dialog for this run. Approve Live Effects separately.",
  ];
  const all = ["Confirm the expected result for C1", ...other];
  expect(message(preview()).questions).toEqual(all);
  expect(read()).toBe(0);
  const reply = message(start("partial"));
  expect(reply.questions).toEqual(other);
  expect(stored("partial")).toMatchObject({ questions: reply.questions, gaps: reply.gaps });
  settings(true);
  const declined = message(start("declined"));
  expect(declined.jira_notice).toEqual({ no_match: ["C1", "C10"] });
  expect(declined.questions).toEqual(all);
  expect(stored("declined")).toMatchObject({ questions: declined.questions, gaps: declined.gaps });
}, 20000);
test("successful inference reports no unresolved questions", () => {
  const { start, stored } = scenario();
  const reply = message(start("resolved"));
  expect(reply.jira_notice).toBeUndefined();
  expect(reply.questions).toEqual([]);
  expect(stored("resolved")).toMatchObject({ questions: reply.questions });
});
test("ticket starts verify current source without republishing the map", () => {
  const { start, read, stamp } = scenario();
  const first = stamp();
  expect(first).toBeTruthy();
  for (let i = 1; i <= 4; i++) {
    expect(start(`trial${i}`)).toContain("Ticket + Code");
    expect(stamp()).toBe(first);
    expect(read()).toBe(i);
  }
}, 20000);
test("unusable ticket replies are read once and cannot revive inferred authority", () => {
  const { start, read, respond, stored } = scenario();
  for (const [name, raw] of [
    ["partial", JSON.stringify({ ...live, fields: { ...live.fields, comment: { total: 1, comments: [] } } })],
    ["unverifiable", JSON.stringify({ ...live, self: "" })],
    ["unavailable", "invalid response"],
  ] as const) {
    respond(raw);
    const reply = message(start(name));
    expect(reply.inferred).toEqual({});
    expect(reply.jira_notice).toEqual({ [name]: ["C1"] });
    expect(stored(name)).not.toHaveProperty("jira_notice");
    expect(stored(name)).toMatchObject({ gaps: reply.gaps, questions: reply.questions });
    expect(read()).toBe(1);
  }
}, 20000);
test("a changed route invalidates a mapped source citation even when the cited line still matches", () => {
  const { start, stamp, path } = scenario();
  const before = stamp();
  writeFileSync(
    path,
    'export function Order(){\nreturn <h1>Orders</h1>\n}\nexport const routes = [{path:"/different",component: Order}]',
  );
  expect(start("edited")).not.toContain("Ticket + Code");
  expect(stamp()).toBe(before);
});
test("strict confirmation and standalone starts keep approved Jira claims but never infer from prose", () => {
  const { start, settings, read, journal, respond } = scenario();
  settings(true);
  expect(start("manual")).not.toContain("Ticket + Code");
  expect(read()).toBe(1);
  respond(
    JSON.stringify({ ...live, fields: { ...live.fields, description: `Acceptance Criteria:\n${expected}` } }),
  );
  start("strict");
  settings();
  start("solo", "run");
  for (const id of ["strict", "solo"])
    expect(journal(id)).toMatchObject({ claims: [{ status: "Approved", expected }], inferred: {} });
  expect(read()).toBe(2);
}, 20000);
test("a pasted plan cannot establish live authority", () => {
  const { start, read, journal } = scenario(true);
  expect(message(start("copy")).jira_notice).toEqual({ pasted: ["C1"] });
  expect(journal("copy")).toEqual({ site: "", claims: [], inferred: {} });
  start("solo", "run");
  expect(journal("solo")).toEqual({ site: "", claims: [], inferred: {} });
  expect(read()).toBe(0);
});
test("a requested case retains its exact approved citation but still asks about intent", () => {
  const { start, respond, journal, cli, row, stored } = scenario();
  const criteria = (suffix: string) =>
    JSON.stringify({
      ...live,
      fields: { ...live.fields, description: `Acceptance Criteria:\n${expected}${suffix}` },
    });
  respond(criteria(""));
  start("original");
  const ticket = journal("original") as { claims: { source: string }[] };
  const source = ticket.claims[0]?.source;
  cli(
    "plans",
    "confirm",
    "demo",
    "--record",
    JSON.stringify([{ id: row.id, expected, source: "Previous answer" }]),
  );
  const save = (source?: string) =>
    cli(
      "plans",
      "save",
      "demo",
      "--record",
      JSON.stringify({ cases: [{ ...row, intent: "UNCONFIRMED", source }], final: true }),
    );
  save("jira discussion");
  expect(message(start("note")).jira_notice).toBeUndefined();
  save(source);
  for (const mode of ["test", "run"]) {
    const reply = message(start(mode, mode));
    expect(reply.jira_notice).toBeUndefined();
    expect(reply.questions).toEqual(["Confirm the intent for C1"]);
    expect(stored(mode)).toMatchObject({ questions: reply.questions });
  }
  respond(criteria("\nShow prices"));
  const changed = message(start("changed"));
  expect(changed.jira_notice).toEqual({ no_match: ["C1"] });
  expect(changed.questions).toEqual(["Confirm the intent for C1", "Confirm the expected result for C1"]);
}, 20000);

test("a file changed during deployment lookup cannot resolve the expected result", () => {
  const { settings, start, journal } = scenario();
  settings(false, true);
  expect(message(start("deployment")).questions).toEqual(["Confirm the expected result for C1"]);
  expect(journal("deployment")).toMatchObject({ inferred: {} });
});

test.each([
  { total: 1, comments: [] },
  { startAt: 5, total: 1, comments: [{ id: 6, body: "last" }] },
  { startAt: 5, comments: [{ id: 6, body: "last" }] },
])("standalone starts withhold incomplete Jira criteria (%j)", (comment) => {
  const { start, respond, journal, read } = scenario();
  respond(
    JSON.stringify({
      ...live,
      fields: {
        ...live.fields,
        description: `Acceptance Criteria:\n${expected}`,
        comment,
      },
    }),
  );
  start("solo", "run");
  expect(read()).toBe(1);
  expect(journal("solo")).toEqual({ site: "", claims: [], inferred: {} });
});

test("a busy ledger requires a fresh start before accepting inferred evidence", () => {
  const { folder, launch, start, stored } = scenario();
  const db = connectLedger(join(folder, "ledger.db"));
  try {
    const result = write(db, () => launch("plans", "start", "demo", "--command", "test", "--run", "busy"));
    expect(result.status).toBe(1);
    expect(result.stderr).toContain("Retry plans start to recheck the source");
  } finally {
    db.close();
  }
  expect(stored("busy")).toBeUndefined();
  expect(start("busy")).toContain("Ticket + Code");
}, 20000);

test("direct starts explain incomplete evidence without recording the notice or claiming drift", () => {
  const { preview, cli, respond, read, stored } = scenario();
  const input = JSON.stringify(message(preview()));
  respond(JSON.stringify({ ...live, fields: { ...live.fields, comment: { total: 1, comments: [] } } }));
  const reply = cli("report", "direct", "--record", input);
  expect(reply).toContain("Jira evidence incomplete. Confirm the expected result.");
  expect(reply).not.toContain("citation");
  expect(stored("direct")).not.toHaveProperty("jira_notice");
  expect(read()).toBe(1);
});

test("a failed refresh retires inference once and preserves the start for offline rendering", () => {
  const { start, cli, stored, read, respond } = scenario();
  start("trial");
  const original = stored("trial");
  respond("denied");
  const refresh = () => cli("report", "trial", "--record", '{"kind":"refresh-jira"}');
  const first = refresh();
  expect(first).toContain("Jira evidence unavailable.");
  expect(first).toContain("Retired 1 Ticket + Code expectation. Start a new test to recompute");
  expect(first).not.toContain("citation");
  expect(refresh()).toBe(
    "Recorded refresh-jira (entry 3). Jira evidence unavailable. Confirm the expected result.\n",
  );
  expect(stored("trial")).toEqual(original);
  cli("report", "trial");
  expect(read()).toBe(2);
});

test("refresh compares only matching trusted citations and forgets an unavailable comparison", () => {
  const { start, cli, respond, read } = scenario();
  const criteria = (suffix = "") =>
    respond(
      JSON.stringify({
        ...live,
        fields: { ...live.fields, description: `Acceptance Criteria:\n${expected}${suffix}` },
      }),
    );
  const refresh = () => cli("report", "drift", "--record", '{"kind":"refresh-jira"}');
  criteria();
  start("drift");
  expect(refresh()).toBe("Recorded refresh-jira (entry 2).\n");
  criteria("\nShow prices");
  expect(refresh()).toContain("No applicable trusted Jira criterion matched.");
  expect(read()).toBe(1);
  respond("denied");
  expect(refresh()).not.toContain("citation");
  criteria();
  expect(refresh()).toBe("Recorded refresh-jira (entry 5).\n");
  criteria("\nHide orders");
  expect(refresh()).toContain("No applicable trusted Jira criterion matched.");
});

test("changed trust affects new decisions after refresh while earlier decisions keep their source", () => {
  const { start, cli, respond, read, journal, folder, events } = scenario();
  respond(
    JSON.stringify({ ...live, fields: { ...live.fields, description: `Acceptance Criteria:\n${expected}` } }),
  );
  start("frozen");
  start("updated");
  const { claims } = journal("frozen") as { claims: { source: string }[] };
  const source = claims[0]?.source;
  const decide = (id: string) =>
    cli(
      "report",
      id,
      "--record",
      JSON.stringify({
        kind: "decision",
        case: "C1",
        attempt: 1,
        rule: "Current",
        expected,
        source,
        note: "Viewed heading",
        verified: true,
        authorized: false,
      }),
    );
  writeFileSync(join(folder, "config.toml"), '[app]\nbase_url="https://app.test"\n');
  decide("frozen");
  for (const id of ["frozen", "updated"]) {
    const reply = cli("report", id, "--record", '{"kind":"refresh-jira"}');
    expect(reply).toContain("Jira check skipped.");
    expect(reply).not.toMatch(/revoked|citation/i);
  }
  decide("updated");
  expect(events("frozen")[1]).toMatchObject({ rule: "Current", source });
  expect(events("updated").at(-1)).toMatchObject({ rule: "Gap" });
  expect(read()).toBe(2);
}, 20000);
