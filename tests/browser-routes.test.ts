import { expect, test } from "vitest";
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
