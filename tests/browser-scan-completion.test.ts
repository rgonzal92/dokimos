import { existsSync } from "node:fs";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { control } from "../src/browser/hosts/index.ts";
import { render } from "../src/core/report/index.ts";
import { evaluateRun, readRun, record } from "../src/store/report.ts";
import { idOf, recordedRun } from "./run-client.ts";

const pages = ["/items"];
const live = {
  route: "/items",
  account: ["#account", "Sandbox"],
  context: { scope: ["#agency", "South"] },
  role: ["#role", "Manager"],
  ready: ["h1", "Items"],
};
const header = `<!doctype html><link rel=icon href="data:,"><h1>Items</h1>
<div id=account>Sandbox</div><div id=agency>South</div><div id=role>Manager</div>
<button id=ready>Ready</button>`;

async function open(shared: boolean, body: string, required: boolean, frame: boolean) {
  const item = {
    id: "C1",
    intent: "CHECK BEHAVIOR",
    criteria: ["Shown"],
    prerequisites: [],
    pages,
    accessibility: {
      region: "#panel",
      frames: frame ? ["#child"] : [],
      required: required ? "button-name" : null,
    },
  };
  const run = await recordedRun(
    (_, res) => void res.writeHead(200, { "content-type": "text/html" }).end(header + body),
    {
      pages,
      settings: `shared=${shared}\nheadless=false\nkeep_raw_console=true`,
      start: { cases: [item, { ...item, id: "C2", accessibility: undefined }], selected: ["C1", "C2"] },
    },
  );
  const { workspace, client, send, reset, batch, decision } = run;
  if (shared)
    onTestFinished(async () => {
      await client.close();
      expect((await control("release", workspace)).ok).toBe(true);
    });
  const opened = await send(await reset(), [{ op: "goto", target: "/items" }], [decision(), batch()]);
  expect(opened.ok, opened.error ?? "").toBe(true);
  const snapshot_id = idOf(opened.snapshot);
  const target = opened.snapshot?.match(/(e\d+) button Ready/)?.[1];
  return { ...run, snapshot_id, target, snapshot: opened.snapshot };
}

async function scan(
  shared: boolean,
  body: string,
  { required = true, screenshot = true, value = "visible", frame = false, marked = true } = {},
) {
  const { db, workspace, snapshot_id, target, batch, decision, send, hits } = await open(
    shared,
    body,
    required,
    frame,
  );
  const expected = required ? "Accessibility button-name in #panel" : "Shown";
  const plan = [
    decision(2, { live: marked ? live : undefined, expected }),
    { ...batch(2), scan: true, snapshot_id },
  ];
  const result = await send(snapshot_id, [{ op: "check", target, value }], plan, {
    snapshot: false,
    screenshot,
  });
  const history = readRun(db, "trial");
  const row = history.findLast((entry) => entry.kind === "observation");
  expect(row?.began, result.error ?? "").toMatchObject({ binding: { batch: result.batch, scan: true } });
  expect(hits).toEqual(["/items"]);
  expect(result).not.toHaveProperty("scan");
  expect(JSON.stringify(result)).not.toMatch(/button-name|#panel|Sandbox|South|Manager/);
  const assessment = {
    kind: "assessment",
    case: "C1",
    attempt: 2,
    batch: result.batch,
    actual: "Ready",
    conclusion: result.check_failed ? "contradiction" : "match",
    decisive: true,
    viewed: false,
  };
  const last = history.at(-1);
  if (last?.kind !== "fault") record(db, "trial", assessment, { workspace });
  const report = evaluateRun(db, "trial", workspace);
  const next = () => record(db, "trial", decision(1, { case: "C2" }), { workspace });
  return {
    result,
    row,
    last,
    next,
    workspace,
    verdict: report.results[0]?.verdict,
    text: render("trial", report).text,
  };
}

const named = "<section id=panel><button>OK</button></section>";
const unnamed = "<section id=panel><button></button></section>";
const embedded = "<section id=panel><button>OK</button><iframe srcdoc='<p>Child</p>'></iframe></section>";
function onRead(change: string) {
  return `<script>
    Object.defineProperty(document.getElementById("ready"), "innerText", { get() {
      ${change}
      return "Ready";
    }});
  </script>`;
}
for (const shared of [false, true]) {
  test.each([
    ["PASS", named],
    ["FAIL", unnamed],
  ])(
    `a required scan can establish %s under verified live conditions (shared=${shared})`,
    async (verdict, body) => {
      const checked = await scan(shared, body);
      expect(checked).toMatchObject({
        result: { ok: true, steps_completed: 1 },
        row: { live_checked: true, error: null, scan: { gap: "" } },
        verdict,
      });
    },
    30000,
  );

  test.each([
    ["unavailable", false, "", "PASS"],
    ["unavailable", true, "", "BLOCKED"],
    ["frames omitted", false, embedded, "PASS"],
    ["frames omitted", true, embedded, "BLOCKED"],
    ["truncated", false, `<section id=panel>${"<button></button>".repeat(33)}</section>`, "PASS"],
  ] as const)(
    `a "%s" Gap only blocks required evidence (required=%s, shared=${shared})`,
    async (gap, required, body, verdict) => {
      const checked = await scan(shared, body, { required });
      expect(checked).toMatchObject({
        result: { ok: !required, steps_completed: 1 },
        row: { error: required ? "read_interrupted" : null, scan: { gap } },
        verdict,
      });
      if (required) expect(checked.result.error).toContain("accessibility evidence incomplete");
      else expect(checked.row?.live_checked).toBe(true);
      expect(checked.text).toContain(`"gap":"${gap}"`);
    },
    30000,
  );

  test.each([
    ["Ref", 'this.setAttribute("aria-label", "Other")', false],
    ["address", 'history.replaceState(null, "", "/items?filter=other")', true],
    ["route", 'history.replaceState(null, "", "/review")', true],
  ] as const)(
    `an unavailable advisory area cannot hide a changed %s (shared=${shared})`,
    async (what, change, frame) => {
      const checked = await scan(shared, onRead(change), {
        required: false,
        value: "text=Ready",
        frame,
        marked: what !== "route",
      });
      if (what === "address") expect(checked.result.error).toContain("Page changed");
      expect(checked).toMatchObject({
        result: { ok: false, steps_completed: 1 },
        row: { live_checked: false, error: "read_interrupted" },
        verdict: "BLOCKED",
      });
    },
    30000,
  );

  test.each(["text=Ready", "text=Closed"])(
    `a replaced scan root cannot prove a UI match or contradiction for %s (shared=${shared})`,
    async (value) => {
      const page =
        named +
        onRead('const panel = document.getElementById("panel"); panel.replaceWith(panel.cloneNode(true));');
      const checked = await scan(shared, page, { required: false, value });
      expect(checked).toMatchObject({
        result: { ok: false },
        row: { live_checked: false, error: "read_interrupted", scan: { gap: "changed state" } },
        verdict: "BLOCKED",
      });
    },
    30000,
  );

  test(`an unrelated attribute change preserves the functional and scan evidence (shared=${shared})`, async () => {
    const page = named + onRead('document.getElementById("panel").setAttribute("data-phase", "late")');
    const checked = await scan(shared, page, { required: false, value: "text=Ready" });
    expect(checked).toMatchObject({
      result: { ok: true },
      row: { live_checked: true, error: null, scan: { gap: "" } },
      verdict: "PASS",
    });
  }, 30000);

  test.each([
    [true, true, named],
    [true, false, ""],
    [false, false, ""],
  ] as const)(
    `a stable UI contradiction keeps its automatic picture (live=%s, required=%s, shared=${shared})`,
    async (marked, required, body) => {
      const checked = await scan(shared, body, { marked, required, value: "disabled", screenshot: false });
      expect(checked).toMatchObject({
        result: { ok: false, check_failed: true, steps_completed: 0 },
        row: {
          live_checked: marked,
          error: "check_failed",
          screenshot: expect.stringMatching(/fail-.*\.png$/),
        },
        verdict: "FAIL",
      });
      if (!required) expect(checked.row?.scan).toMatchObject({ gap: "unavailable" });
    },
    30000,
  );

  test.each([
    ["account", "text=Ready", 1],
    ["agency", "text=Closed", 0],
    ["role", "text=Ready", 1],
    ["dispatch", "text=Ready", 0],
  ] as const)(
    `a changed identity during a scan stops the run (%s, shared=${shared})`,
    async (marker, value, completed) => {
      const changed =
        marker === "dispatch"
          ? `<script>let reads=0; Object.defineProperty(document.getElementById("account"), "innerText", {
            get() { return ++reads === 1 ? "Sandbox" : "Other"; }
          })</script>`
          : onRead(`document.getElementById("${marker}").textContent = "Other"; console.error("Other");`);
      const checked = await scan(shared, named + changed, { required: false, value });
      expect(checked).toMatchObject({
        result: { ok: false, steps_completed: completed, screenshot_path: null },
        row: { live_checked: false, error: "safety", screenshot: null, diagnostics: [], raw_console: false },
        last: { kind: "fault", category: "safety" },
        verdict: "BLOCKED",
      });
      expect(checked.result.check_failed).toBeFalsy();
      expect(JSON.stringify(checked)).not.toContain("Other");
      expect(existsSync(join(checked.workspace, ".dokimos/runs/trial/console-raw.jsonl"))).toBe(false);
      expect(checked.next).toThrow(/safety fault stops the run/i);
    },
    30000,
  );

  test(`a lost readiness marker leaves other cases available (shared=${shared})`, async () => {
    const changed = onRead('document.querySelector("h1").textContent = "Loading";');
    const checked = await scan(shared, named + changed, { value: "text=Ready" });
    expect(checked.row).toMatchObject({ live_checked: false, error: "read_interrupted" });
    expect(checked.next).not.toThrow();
  }, 30000);

  test(`a mismatch before claiming a scan leaves the run unchanged (shared=${shared})`, async () => {
    const { db, send, decision, batch, target, snapshot_id } = await open(shared, named, false, false);
    const saved = readRun(db, "trial");
    const wrong = { ...live, account: ["#account", "Other"] };
    const plan = [decision(2, { live: wrong }), { ...batch(2), scan: true, snapshot_id }];
    const refused = await send(snapshot_id, [{ op: "check", target, value: "visible" }], plan);
    expect(refused).toMatchObject({ ok: false, steps_completed: 0, screenshot_path: null });
    expect(refused.error).toContain("Nothing was sent or saved");
    expect(readRun(db, "trial")).toEqual(saved);
  }, 30000);

  test(`an interrupted read keeps its error when the target changes (shared=${shared})`, async () => {
    const stopped = onRead('this.setAttribute("aria-label", "Other"); throw Error("private details");');
    const checked = await scan(shared, stopped, { required: false, value: "text=Ready" });
    expect(checked).toMatchObject({
      result: {
        ok: false,
        halted: "read",
        steps_completed: 0,
        error: expect.stringMatching(/UI check unavailable/),
      },
      row: { live_checked: false, error: "read_interrupted" },
      verdict: "BLOCKED",
    });
    expect(JSON.stringify(checked)).not.toContain("private details");
  }, 30000);

  test(`selecting a frame cannot authorize its Ref for a scan (shared=${shared})`, async () => {
    const frame = '<iframe id=child srcdoc="<section id=panel><button>Child</button></section>"></iframe>';
    const { db, send, decision, batch, snapshot, snapshot_id } = await open(shared, frame, false, true);
    const target = snapshot?.match(/(f\d+e\d+) button Child/)?.[1];
    expect(target).toMatch(/^f\d+e\d+$/);
    const saved = readRun(db, "trial");
    const plan = [decision(2, { live }), { ...batch(2), scan: true, snapshot_id }];
    const refused = await send(snapshot_id, [{ op: "check", target, value: "visible" }], plan);
    expect(refused).toMatchObject({ ok: false, steps_completed: 0, screenshot_path: null });
    expect(refused.error).toContain("main-frame Ref");
    expect(readRun(db, "trial")).toEqual(saved);
  }, 30000);

  test(`a required scan without a picture earns no verdict (shared=${shared})`, async () => {
    const checked = await scan(shared, named, { screenshot: false });
    expect(checked).toMatchObject({
      result: { ok: true, steps_completed: 1 },
      row: { screenshot: null, scan: { gap: "" } },
      verdict: "BLOCKED",
    });
  }, 30000);

  test(`an advisory scan retains DOM proof and the screenshot with an overlay (shared=${shared})`, async () => {
    const cover = '<div style="position:fixed;inset:0;background:white"></div>';
    const checked = await scan(shared, cover, { required: false });
    expect(checked).toMatchObject({
      result: { ok: true, screenshot_path: expect.any(String) },
      row: { live_checked: true, screenshot: expect.any(String) },
    });
  }, 30000);

  test(`an advisory scan keeps a sign-in safety stop (shared=${shared})`, async () => {
    const expired = onRead('history.replaceState(null, "", "/login")');
    const checked = await scan(shared, expired, { required: false, value: "text=Ready" });
    expect(checked).toMatchObject({
      result: { ok: false, auth_expired: true },
      row: { live_checked: false, error: "safety", screenshot: null },
      last: { kind: "fault", category: "safety" },
      verdict: "BLOCKED",
    });
  }, 30000);
}
