import * as v from "valibot";
import { expect, test } from "vitest";
import { act } from "../src/core/models.ts";
import { readRun } from "../src/store/report.ts";
import { type Input, idOf, recordedRun } from "./run-client.ts";

const first = { op: "goto", target: "/items/list" } as const;
async function site(onclick = "") {
  const run = await recordedRun(
    (_, res) =>
      void res
        .writeHead(200, { "content-type": "text/html" })
        .end(`<button onclick="${onclick}">Review</button>`),
    { pages: [first.target, "/items/details", "/other"] },
  );
  const open = (steps: Input["steps"]) =>
    run.reset().then((id) => run.send(id, [first, ...steps], [run.decision(), run.batch()]));
  return { ...run, open };
}

test.each([
  ["details?filter=all", true],
  ["other", false],
  ["/unlisted", false],
  ["#/unlisted", false],
] as const)("a second goto checks the resolved address %s before sending", async (target, permitted) => {
  const { open, hits, db } = await site();
  const result = await open([{ op: "goto", target }]);
  const completed = permitted ? 2 : 1;
  expect(hits).toEqual(permitted ? [first.target, "/items/details?filter=all"] : [first.target]);
  expect(result).toMatchObject({ ok: permitted, steps_completed: completed });
  expect(readRun(db, "trial").at(-1)).toMatchObject({ kind: "observation", completed });
});

test.each([
  { op: "wait", target: "role:button:Review", save_as: "choose" },
  { op: "check", target: "role:button:Review", value: "visible" },
  { op: "reload" },
  { op: "back" },
] as const)("a later $op refuses an unlisted page and preserves the click", async (step) => {
  const back = step.op === "back" ? "history.pushState(null,'','/items/list?new')" : "";
  const { open, send, batch, hits, db } = await site(`history.pushState(null,'','/unlisted');${back}`);
  const opened = await open([]);
  const result = await send(
    idOf(opened.snapshot),
    [{ op: "click", target: "role:button:Review" }, step],
    batch(),
  );
  expect(hits).toEqual([first.target]);
  expect(result).toMatchObject({ ok: false, steps_completed: 1, cache: [] });
  expect(readRun(db, "trial").at(-1)).toMatchObject({ kind: "observation", completed: 1 });
});

test("a permitted first relative goto uses the open page, then allows back and reload", async () => {
  const { open, send, batch, hits } = await site();
  const opened = await open([]);
  const result = await send(
    idOf(opened.snapshot),
    [{ op: "goto", target: "details" }, { op: "back" }, { op: "reload" }],
    batch(),
  );
  expect(result).toMatchObject({ ok: true, steps_completed: 3, matched_route: first.target });
  expect(hits).toContain("/items/details");
  expect(hits.at(-1)).toBe(first.target);
});

test("recorded runs surface specific admission refusals and keep a safe fallback on unexpected errors", async () => {
  const cases = [
    {
      id: "C1",
      intent: "CHECK BEHAVIOR",
      criteria: ["Shown"],
      pages: ["/items"],
      prerequisites: [],
      protected: true,
    },
    { id: "C3", intent: "CHECK BEHAVIOR", criteria: ["Shown"], pages: ["/items"], prerequisites: [] },
  ];
  const run = await recordedRun(
    (_, res) => void res.writeHead(200, { "content-type": "text/html" }).end("<button>Review</button>"),
    { pages: ["/items"], start: { cases, selected: ["C1", "C3"] } },
  );
  const startId = await run.reset();
  const missingLive = await run.send(
    startId,
    [{ op: "goto", target: "/items" }],
    [run.decision(), run.batch()],
  );
  expect(missingLive.ok).toBe(false);
  expect(missingLive.error).toContain("Protected case needs live markers.");
  expect(missingLive.error).not.toContain("An open run needs plan");

  const c3Opened = await run.send(
    startId,
    [{ op: "goto", target: "/items" }],
    [run.decision(2, { case: "C3", rule: "Prerequisite" }), { ...run.batch(2), case: "C3" }],
  );
  expect(c3Opened.ok, c3Opened.error ?? "").toBe(true);
  const openConflict = await run.send(
    idOf(c3Opened.snapshot),
    [{ op: "check", target: "role:button:Review", value: "visible" }],
    { ...run.batch(1), case: "C1" },
  );
  expect(openConflict.ok).toBe(false);
  expect(openConflict.error).toContain("C3 attempt 2 is still open.");
  expect(openConflict.error).not.toContain("An open run needs plan");

  const unrecorded = await run.client.execute(
    v.parse(act, {
      run_id: "local",
      steps: [{ op: "check", target: "role:button:Review", value: "visible" }],
    }),
  );
  expect(unrecorded.result?.ok).toBe(false);
  expect(unrecorded.result?.error).toContain("Check setup and the active Run Report.");
  expect(unrecorded.result?.error).not.toMatch(/\/tmp|stack|Error:/);
}, 30000);

test("child routes allow read-only checks and back while blocking writes, and frame_routes map module to shell", async () => {
  const settings = [
    "[map]",
    "[[map.frame_routes]]",
    'origin = "https://module.example.test"',
    'paths = ["/module/items"]',
    "[map.frame_routes.routes]",
    '"/items" = "/module/items"',
  ].join("\n");
  const run = await recordedRun(
    (_, res) => void res.writeHead(200, { "content-type": "text/html" }).end("<button>Detail</button>"),
    {
      pages: ["/module/items"],
      application: 'allowed_hosts = ["module.example.test"]',
      settings,
      start: {
        pages: ["/module/items"],
        cases: [
          {
            id: "C1",
            intent: "CHECK BEHAVIOR",
            criteria: ["Shown"],
            pages: ["/module/items"],
            prerequisites: [],
          },
        ],
      },
    },
  );
  const startId = await run.reset();
  const opened = await run.send(startId, [{ op: "goto", target: "/items" }], [run.decision(1), run.batch(1)]);
  expect(opened.ok, opened.error ?? "").toBe(true);
  const childRead = await run.send(
    idOf(opened.snapshot),
    [
      { op: "goto", target: "/items/42/history" },
      { op: "check", target: "role:button:Detail", value: "visible" },
      { op: "back" },
    ],
    [run.decision(2), run.batch(2)],
  );
  expect(childRead.ok, childRead.error ?? "").toBe(true);
  expect(childRead.steps_completed).toBe(3);
  const childWrite = await run.send(
    idOf(childRead.snapshot),
    [
      { op: "goto", target: "/items/42/history" },
      { op: "click", target: "role:button:Detail" },
    ],
    [run.decision(3), run.batch(3)],
  );
  expect(childWrite.ok).toBe(false);
  expect(childWrite.error).toContain("Verify this check on a Page from its case.");
}, 30000);
