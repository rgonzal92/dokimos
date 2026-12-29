import { expect, onTestFinished, test } from "vitest";
import { control } from "../src/browser/hosts/index.ts";
import { evaluateRun, readRun, record } from "../src/store/report.ts";
import { type Input, idOf, recordedRun } from "./run-client.ts";

const check = { op: "check", target: "role:button:Sample", value: "visible" } as const;
const wait = { op: "wait", target: "role:button:Other" } as const;
const marked = "<button data-pii>Sample</button>";
const pages = ["/items"];

async function open(shared: boolean, body: string, { visual = true, transition = false } = {}) {
  const item = {
    id: "C1",
    intent: "CHECK BEHAVIOR",
    criteria: ["Shown"],
    pages,
    prerequisites: [],
    visual,
    transition,
  };
  const html = `<!doctype html><link rel=icon href="data:,">${body}<button>Other</button>`;
  const { workspace, db, client, hits, send, reset, batch, decision } = await recordedRun(
    (_, res) => void res.writeHead(200, { "content-type": "text/html" }).end(html),
    { pages, settings: shared ? "shared=true\nheadless=false" : "", start: { cases: [item] } },
  );
  if (shared)
    onTestFinished(async () => {
      await client.close();
      expect((await control("release", workspace)).ok).toBe(true);
    });
  const opened = await send(await reset(), [{ op: "goto", target: "/items" }], [decision(), batch()]);
  expect(opened.ok, opened.error ?? "").toBe(true);
  const attempt = transition ? 2 : 1;
  const before = transition
    ? await send(idOf(opened.snapshot), [check, wait], [decision(2), batch(2)], { screenshot: true })
    : opened;
  const assess = async (steps: Input["steps"], screenshot = true) => {
    const seen = await send(idOf(before.snapshot), steps, batch(attempt), { screenshot });
    expect(seen.screenshot_path, seen.error ?? "").toBeTruthy();
    const row = readRun(db, "trial").at(-1);
    const assessment = {
      kind: "assessment",
      case: "C1",
      attempt,
      batch: seen.batch,
      actual: "Shown",
      conclusion: seen.check_failed ? "contradiction" : "match",
      decisive: true,
      viewed: visual,
    };
    record(db, "trial", assessment, { workspace });
    return { seen, recorded: row?.covered, verdict: evaluateRun(db, "trial", workspace).results[0]?.verdict };
  };
  return { assess, hits, before, frame: opened.snapshot?.match(/ (f\d+) iframe/)?.[1] };
}

const failed = { ...check, value: "disabled" };
const sibling = { ...check, target: wait.target };
const missing = { ...check, target: "css:#missing", value: "hidden" };
const count = { ...check, target: "css:button", value: "count=2" };
const wide = '<button style="width:250px;height:60px"><span data-pii>Sample</span></button>';
const native = (type: string, left = 88) =>
  `<span data-pii style="position:absolute;left:${left}px;top:24px;width:80px;height:30px"></span>
  <input aria-label="Sample" type=${type} value=Sample style="position:absolute;left:5px;top:10px;width:250px;height:60px">`;
const blocked = { seen: { ok: true, covered: "proof" }, recorded: "proof", verdict: "BLOCKED" };

test.each([
  ["a trailing wait", false, marked, [check, wait]],
  ["a trailing wait", true, marked, [check, wait]],
  ["a narrow label", false, wide, [check]],
  ["a narrow label", true, wide, [check]],
  ["a native button caption", false, native("button"), [check]],
  ["a native submit caption", true, native("submit"), [check]],
  ["a native reset caption", false, native("reset"), [check]],
] as const)(
  "a reviewed picture cannot bypass a mask with %s, shared=%s",
  async (_, shared, body, steps) => {
    const { assess } = await open(shared, body);
    expect(await assess([...steps])).toMatchObject(blocked);
  },
  30000,
);

test.each([
  ["automatic", false, marked, [failed], false, "proof", "BLOCKED"],
  ["automatic", true, marked, [failed], false, "proof", "BLOCKED"],
  ["early", false, marked, [failed, wait], true, "proof", "BLOCKED"],
  ["clear", false, "<button>Sample</button>", [failed], false, undefined, "FAIL"],
] as const)(
  "visual review of a failed UI Check (%s, shared=%s)",
  async (_, shared, body, steps, screenshot, covered, verdict) => {
    const { assess } = await open(shared, body);
    const result = await assess([...steps], screenshot);
    expect(result.seen).toMatchObject({ ok: false, check_failed: true, steps_completed: 0 });
    expect([result.seen.covered, result.recorded, result.verdict]).toEqual([covered, covered, verdict]);
  },
  30000,
);

test.each([
  ["a clear sibling", [check, sibling], "proof", "BLOCKED"],
  ["an absent target", [check, missing], "proof", "BLOCKED"],
  ["a count of one", [{ ...check, value: "count=1" }, sibling], "proof", "BLOCKED"],
  ["a count of several", [check, count], "proof", "BLOCKED"],
  ["mixed checks", [sibling, check, missing, count, wait], "proof", "BLOCKED"],
  ["a masked final wait", [sibling, { ...wait, target: check.target }], "proof", "BLOCKED"],
  ["no unique visible target", [count, missing, { ...missing, value: "count=0" }], undefined, "PASS"],
  ["a later click", [check, { op: "click", target: wait.target }, sibling], undefined, "PASS"],
  ["navigation", [check, { op: "reload" }, sibling], undefined, "PASS"],
] as const)(
  "judge the controls in the final view after %s",
  async (_, steps, covered, verdict) => {
    const { assess } = await open(false, marked);
    const result = await assess([...steps]);
    expect(result.seen.ok, result.seen.error ?? "").toBe(true);
    expect([result.seen.covered, result.recorded, result.verdict]).toEqual([covered, covered, verdict]);
  },
  30000,
);

test("a masked image still supports a nonvisual UI Check", async () => {
  const { assess } = await open(false, marked, { visual: false });
  expect(await assess([check, wait])).toMatchObject({
    seen: { ok: true, covered: "proof" },
    recorded: "proof",
    verdict: "PASS",
  });
}, 30000);

test("a framed button's small mask is checked at its position in the main picture", async () => {
  const { assess, frame } = await open(false, `<iframe style="margin-left:250px" srcdoc='${wide}'></iframe>`);
  expect(frame).toMatch(/^f\d+$/);
  expect(await assess([{ ...check, scope: frame }, wait])).toMatchObject(blocked);
}, 30000);

test.each([
  ["separate", "<label for=box data-pii>Sample</label><input id=box type=checkbox>"],
  ["ARIA", "<span id=name data-pii>Sample</span><div id=box role=checkbox aria-labelledby=name></div>"],
  [
    "shadow",
    '<div id=box role=checkbox></div><script>box.attachShadow({mode:"open"}).innerHTML="<span data-pii>Sample</span>"</script>',
  ],
  [
    "slotted",
    `<x-row><span data-pii>Sample</span></x-row><script>
    document.querySelector("x-row").attachShadow({mode:"open"}).innerHTML=
    '<button id=box style="width:250px;height:60px"><slot></slot></button>'</script>`,
  ],
  ["tab", "<div id=box role=tab><span data-pii>Sample</span></div>"],
])(
  "a masked %s label blocks visual credit",
  async (_, html) => {
    const { assess } = await open(false, `<style>#box{display:block;width:180px;height:40px}</style>${html}`);
    expect(await assess([{ ...check, target: "css:#box" }])).toMatchObject(blocked);
  },
  30000,
);

test("a clear wait cannot certify a replacement with the same label", async () => {
  const { assess } = await open(
    false,
    `<button id=sample>Sample</button><script>
    Object.defineProperty(sample, "innerText", {get(){
      this.replaceWith(this.cloneNode(true)); return "Sample";
    }});
    </script>`,
  );
  expect(await assess([{ ...check, value: "text=Sample" }, wait])).toMatchObject({
    seen: { ok: false, steps_completed: 2, halted: "cropped" },
    verdict: "BLOCKED",
  });
}, 30000);

test.each([false, true])(
  "an earlier or failed check cannot scroll to an off-screen target, requested=%s",
  async (requested) => {
    const { assess, hits } = await open(
      false,
      `<button style="position:absolute;top:200vh">Sample</button>
    <script>addEventListener("scroll", () => fetch("/scrolled"))</script>`,
    );
    const result = await assess(requested ? [check, wait] : [failed], requested);
    expect(result).toMatchObject({ seen: { ok: false, halted: "cropped" }, verdict: "BLOCKED" });
    expect(hits).toEqual(["/items"]);
  },
  30000,
);

test.each([
  ["data-pii", "proof", "BLOCKED"],
  ["", undefined, "PASS"],
])(
  "a visual transition checks even the label in its first image (%s)",
  async (mark, covered, verdict) => {
    const { assess, before } = await open(
      false,
      `<button style="width:250px;height:60px"><span ${mark}>Sample</span></button>
    <button onclick="document.body.style.background='navy'">Change</button>`,
      { transition: true },
    );
    expect(before.ok, before.error ?? "").toBe(true);
    expect(before.covered).toBe(covered);
    const result = await assess([{ op: "click", target: "role:button:Change" }, sibling]);
    expect(result.seen.ok, result.seen.error ?? "").toBe(true);
    expect([result.seen.covered, result.recorded, result.verdict]).toEqual([undefined, undefined, verdict]);
  },
  30000,
);

test("a replaced final wait target invalidates the picture even with a stable check", async () => {
  const { assess, hits } = await open(
    false,
    `<style>button:last-of-type{position:absolute;top:200vh}</style>
  <button style="position:fixed">Sample</button>
  <script>addEventListener("scroll", () => {
    const other = document.querySelector("button:last-of-type");
    other.replaceWith(other.cloneNode(true));fetch("/replaced");
  }, {once:true})</script>`,
  );
  const result = await assess([check, wait]);
  expect(hits).toEqual(["/items", "/replaced"]);
  expect(result).toMatchObject({
    seen: { ok: false, steps_completed: 2, halted: "cropped" },
    verdict: "BLOCKED",
  });
}, 30000);

test("a mask beside a native caption leaves the button usable", async () => {
  const { assess } = await open(false, native("button", 280));
  const result = await assess([check]);
  expect([result.seen.covered, result.recorded, result.verdict]).toEqual([undefined, undefined, "PASS"]);
}, 30000);

test("a private frame beside a clear label leaves the button and body usable", async () => {
  const { assess } = await open(
    false,
    `<button style="width:250px;height:60px">Sample</button>
    <iframe data-pii srcdoc='<p>Masked</p>'></iframe>`,
  );
  const result = await assess([check, { ...check, target: "css:body" }]);
  expect(result.seen.ok, result.seen.error ?? "").toBe(true);
  expect([result.seen.covered, result.recorded, result.verdict]).toEqual([undefined, undefined, "PASS"]);
}, 30000);
