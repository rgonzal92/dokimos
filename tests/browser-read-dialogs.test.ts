import { join } from "node:path";
import { expect, test } from "vitest";
import { control } from "../src/browser/hosts/index.ts";
import { connectMap } from "../src/store/db.ts";
import { intentNames, pageId } from "../src/store/navigation.ts";
import { evaluateRun, readRun, record } from "../src/store/report.ts";
import { type Input, idOf, recordedRun } from "./run-client.ts";

const confirm = "if(confirm('Apply changes?'))fetch('/apply',{method:'POST'})";
const html = `<!doctype html><link rel=icon href="data:,">
<button onclick="${confirm}">Apply</button>
<div data-testid="items"><div data-testid="item">
  <input type="number" data-testid="qty" aria-label="Count" value="8231">
</div></div>
<div role="region" aria-label="Notes" style="height:85px;overflow:auto" onscroll="this.onscroll=null;${confirm}">
  <div style="height:990px">Notes</div>
</div>`;
const apply = {
  op: "click",
  target: "role:button:Apply",
  save_as: "apply",
  dialog: "accept=Apply changes",
} as const;
const scroll = (view = "") => ({ op: "scroll", scope: view.match(/(e\d+) region Notes/)?.[1] }) as const;

async function site(shared: boolean) {
  const settings = shared ? "shared=true\nheadless=false" : "";
  return recordedRun((_, res) => void res.writeHead(200, { "content-type": "text/html" }).end(html), {
    pages: ["/items"],
    settings,
  });
}

async function refuseRules({ send, batch, db, hits }: Awaited<ReturnType<typeof site>>, view = "") {
  const id = idOf(view);
  const notes = scroll(view);
  const saved = readRun(db, "trial");
  const refuse = async (steps: Input["steps"], hint: string, options = {}) => {
    const denied = await send(id, steps, batch(), options);
    expect(denied, JSON.stringify(steps)).toMatchObject({
      ok: false,
      steps_completed: 0,
      screenshot_path: null,
      error: expect.stringContaining(hint),
    });
  };
  for (const dialog of ["accept=Apply changes", "accept", "dismiss", "accept=x", "invalid", ""]) {
    await refuse([{ ...notes, dialog }], "dialog");
  }
  await refuse([apply, { ...notes, dialog: "dismiss" }], "dialog");
  await refuse([notes, apply], "alone");
  await refuse([notes], "only scope", { find: "Count" });
  expect(hits).toEqual(["/items"]);
  expect(readRun(db, "trial")).toEqual(saved);
}

test.each([false, true])(
  "scroll refuses dialog rules before any effect or claim, shared=%s",
  async (shared) => {
    const run = await site(shared);
    const { workspace, client, send, reset, batch, decision, hits } = run;
    const map = connectMap(join(workspace, ".dokimos/map.db"));
    try {
      const opened = await send(await reset(), [{ op: "goto", target: "/items" }], [decision(), batch()]);
      expect(opened.ok, opened.error ?? "").toBe(true);
      await refuseRules(run, opened.snapshot);
      const names = () => intentNames(map, pageId(map, "/items"));
      expect(names()).toEqual([]);
      let view = opened.snapshot;
      const checked = await send(
        idOf(view),
        [{ op: "check", target: view?.match(/(e\d+) spinbutton Count/)?.[1], value: "valid" }],
        batch(),
      );
      expect(checked).toMatchObject({ ok: true, screenshot_path: null });
      expect(JSON.stringify(checked)).not.toContain("8231");
      view = checked.snapshot;
      for (let n = 0; n < 5; n++) {
        const step = n === 0 ? scroll(view) : { ...scroll(view), dialog: null };
        const moved = await send(idOf(view), [step], batch(), { snapshot: false });
        expect(moved.ok, moved.error ?? "").toBe(true);
        if (n === 0) expect(moved.evidence).toMatchObject({ dialog: 1 });
        expect(idOf(moved.snapshot)).not.toBe(idOf(view));
        view = moved.snapshot;
      }
      expect(hits).toEqual(["/items"]);
      const clicked = await send(idOf(view), [apply], batch());
      expect(clicked).toMatchObject({ ok: true, evidence: { dialog_expected: 1 } });
      expect(hits).toEqual(["/items", "/apply"]);
      expect(names()).toEqual(["apply"]);
      const sixth = await send(idOf(clicked.snapshot), [scroll(clicked.snapshot)], batch());
      expect(sixth.ok, sixth.error ?? "").toBe(true);
    } finally {
      map.close();
      await client.close();
      if (shared) expect((await control("release", workspace)).ok).toBe(true);
    }
  },
  30000,
);

test("prior evidence requires a new assessment after a recorded halt", async () => {
  const { send, reset, batch, decision, db, workspace } = await site(false);
  const check = { op: "check", target: "role:button:Apply", value: "visible" } as const;
  const first = await send(await reset(), [{ op: "goto", target: "/items" }, check], [decision(), batch()], {
    screenshot: true,
  });
  expect(first.ok, first.error ?? "").toBe(true);
  const result = await send(idOf(first.snapshot), [{ op: "press", target: "css:body", value: "a" }], batch());
  const assess = (id?: string) =>
    record(
      db,
      "trial",
      {
        kind: "assessment",
        case: "C1",
        attempt: 1,
        batch: id,
        actual: "Shown",
        conclusion: "match",
        decisive: true,
        viewed: false,
      },
      { workspace },
    );
  expect(result).toMatchObject({ halted: "unsent", steps_completed: 0 });
  expect(() => assess(first.batch)).toThrow(/latest observation/);
  const next = await send(idOf(result.snapshot), [check], batch(), { screenshot: true });
  assess(next.batch);
  expect(evaluateRun(db, "trial", workspace).results[0]?.verdict).toBe("PASS");
});
