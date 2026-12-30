import { expect, test } from "vitest";
import { readRun } from "../src/store/report.ts";
import { type Input, idOf, recordedRun } from "./run-client.ts";

const town = "role:textbox:Town";
const street = "role:textbox:Street";
const fill = { op: "fill", target: town, value: "East" } as const;
const press = (value: string, target?: string) => ({ op: "press", value, target }) as const;
const choose = { op: "select", target: "role:combobox:Colour", value: "Blue" } as const;
const paired = (attributes = "") => `
<form onsubmit="event.preventDefault(); fetch('/other')"><input id=other autofocus aria-label=Street></form>
<form onsubmit="event.preventDefault(); fetch('/submit')"><input id=town aria-label=Town ${attributes}></form>
<script>
document.addEventListener('keydown',e=>fetch('/key-'+e.target.id))
document.addEventListener('input',e=>fetch('/input-'+e.target.id))
</script>`;
async function site(html: string, frame = "", settings = "") {
  const run = await recordedRun(
    (req, res) => {
      res.writeHead(200, { "content-type": "text/html" }).end(req.url === "/frame" ? frame : html);
    },
    { pages: ["/items"], settings },
  );
  const opened = await run.send(
    await run.reset(),
    [{ op: "goto", target: "/items" }],
    [run.decision(), run.batch()],
  );
  expect(opened.ok, opened.error ?? "").toBe(true);
  const send = (steps: Input["steps"], view = opened.snapshot) => run.send(idOf(view), steps, run.batch());
  return { ...run, send, view: opened.snapshot };
}

test("an unapproved frame cannot receive a click before its key is refused", async () => {
  const { send, hits, kinds, view } = await site(
    `<script>document.write('<iframe src="http://localhost:'+location.port+'/frame"></iframe>')</script>
    <button onclick="fetch('/first')">First</button>`,
    `<input type=search aria-label=Find onmouseover="fetch('/hover')" onclick="fetch('/clicked')">`,
  );
  const target = view?.match(/(f\d+e\d+) searchbox Find/)?.[1];
  expect(target).toBeDefined();
  const before = kinds();
  const click = { op: "click", target } as const;
  for (const steps of [
    [click, press("a", target)],
    [{ op: "click", target: "role:button:First" }, click],
  ] as const) {
    const result = await send([...steps]);
    expect(result.error).toMatch(/Frame outside the approved application/);
    expect(result.steps_completed).toBe(0);
    expect(result.batch).toBeUndefined();
    expect(kinds()).toEqual(before);
    expect(hits).toEqual(["/items", "/frame"]);
  }
});

test("refuse a predictable unbound key before clicking, entering, navigating or claiming a batch", async () => {
  const { send, hits, kinds } = await site(
    paired() +
      `
    <button onclick="town.focus();fetch('/clicked')">Focus</button>
    <select aria-label=Colour><option>Red</option><option>Blue</option></select>`,
  );
  const initial = kinds();
  const enter = press("Enter");
  const conflicts: Input["steps"][] = [
    [enter],
    [press("Escape")],
    [press("x")],
    [{ op: "click", target: "role:button:Focus" }, enter],
    [{ op: "goto", target: "/items" }, enter],
    [{ op: "goto", target: "/items" }, fill, press("Enter", street)],
    [choose, enter],
    [press("Enter", "role:button:Focus"), enter],
    [fill, { op: "goto", target: "/items" }, { ...fill, target: street }],
    [fill, press("Tab"), enter],
    [fill, press("Shift+Tab"), press("Enter", street)],
    [fill, press("Enter", street)],
    [{ ...fill, value: "a" }, press("b")],
  ];
  for (const steps of conflicts)
    expect(await send(steps), JSON.stringify(steps)).toMatchObject({ ok: false, steps_completed: 0 });
  expect(hits).toEqual(["/items"]);
  expect(kinds()).toEqual(initial);
  const entered = await send([fill]);
  expect(entered.ok).toBe(true);
  expect((await send([enter], entered.snapshot)).ok).toBe(false);
  expect((await send([press("Enter", town)], entered.snapshot)).ok).toBe(true);
  expect(hits).toEqual(["/items", "/input-town", "/key-town", "/submit"]);
});

test.each(["disabled", "inert", "hidden", "aria-disabled=true"])(
  "an unavailable field (%s) never passes a key to the autofocus form",
  async (attribute) => {
    const { send, hits } = await site(paired(attribute));
    const result = await send([press("Enter", "css:#town")]);
    expect(hits).toEqual(["/items"]);
    expect(result).toMatchObject({ ok: false, steps_completed: 0, halted: "unsent" });
  },
);

const redirects = [
  "other.focus()",
  "queueMicrotask(()=>other.focus())",
  "this.setAttribute('aria-label','Changed')",
];
test.each([
  ...[...redirects, "this.setAttribute('inert','')", "this.hidden=true"].map(
    (handler) => ["key", handler] as const,
  ),
  ...[...redirects, "this.readOnly=true", "history.pushState(null,'','/log-in')"].map(
    (handler) => ["fill", handler] as const,
  ),
])("a focus handler can save a record but cannot redirect a %s (%s)", async (action, handler) => {
  const { send, hits, db } = await site(paired(`onfocus="fetch('/focused');${handler}"`));
  const result = await send([action === "key" ? press("Enter", town) : fill]);
  expect(hits).toEqual(["/items", "/focused"]);
  expect(result).toMatchObject({ ok: false, steps_completed: 0 });
  if (handler.includes("log-in")) expect(result.auth_expired).toBe(true);
  else expect(readRun(db, "trial").at(-1)).toMatchObject({ kind: "observation", error: "execution" });
});

test.each([
  ["", "", true],
  ["style='opacity:0'", "", false],
  ["", "parent.document.querySelector('input').focus()", false],
  ["", "sibling.focus()", false],
  ["sandbox='allow-scripts'", "sibling.focus()", false],
] as const)(
  "a scoped key verifies the owning frame (%s) and focused field (%s)",
  async (outer, focus, ok) => {
    const { send, hits, view } = await site(
      `<input autofocus onkeydown="fetch('/wrong')"><iframe src=/frame ${outer}></iframe>`,
      `<input aria-label=Town onfocus="${focus}" onkeydown="fetch('/intended')">
     <input id=sibling onkeydown="fetch('/wrong')">`,
    );
    const scope = view?.match(/(f\d+) iframe/)?.[1];
    expect(scope).toBeDefined();
    const result = await send([{ ...press("Enter", town), scope }]);
    expect(hits).toEqual(ok ? ["/items", "/frame", "/intended"] : ["/items", "/frame"]);
    expect(result.ok).toBe(ok);
  },
);

test.each([
  "this.form.id='another'",
  "this.setAttribute('form','elsewhere')",
  "this.setAttribute('aria-label','Changed')",
  "history.pushState(null,'','/other')",
  "queueMicrotask(()=>other.focus())",
  "other.focus();this.focus()",
])("a bare key needs the same field, form and uninterrupted focus after input (%s)", async (handler) => {
  const { send, hits } = await site(
    paired(`oninput="${handler}"`) +
      `<form id=elsewhere onsubmit="event.preventDefault();fetch('/wrong-form')"></form>`,
  );
  const result = await send([fill, press("Enter")]);
  expect(hits).toEqual(["/items", "/input-town"]);
  expect(result).toMatchObject({ ok: false, steps_completed: 1, halted: "unsent" });
});

test.each([
  "queueMicrotask(()=>other.focus())",
  "this.onbeforeinput=()=>other.focus()",
  "history.pushState(null,'','/log-in')",
  "location.hash='#/other'",
  "this.onbeforeinput=()=>history.pushState(null,'','/other')",
  "this.onbeforeinput=()=>queueMicrotask(()=>location.hash='#/other')",
])("a later fill never redirects the edit during focus or validation (%s)", async (handler) => {
  const { send, hits } = await site(paired(`onfocus="${handler}"`));
  const result = await send([{ ...fill, target: street }, fill]);
  expect(hits).toEqual(["/items", "/input-other"]);
  expect(result).toMatchObject({ ok: false, steps_completed: 1 });
});

test.each([
  ["date", "2025-17-24", "2020-01-02", false],
  ["number", "bad", "42", false],
  ["date", "2025-02-27", "2025-02-27", true],
  ["number", "-21.3", "-21.3", true],
  ["text", "", "", true],
] as const)(
  "a first %s fill with %s preserves native validation and selection",
  async (type, value, expected, ok) => {
    const initial = type === "date" ? "2020-01-02" : "42";
    const { send, hits } = await site(`
    <input id=field type=${type} value="${initial}" onfocus="fetch('/focus')" oninput="fetch('/input')">
    <button onclick="if(field.value === '${expected}')fetch('/verified')">Check</button>`);
    const result = await send([{ op: "fill", target: "css:#field", value }]);
    expect(result.ok).toBe(ok);
    expect(hits).toEqual(ok ? ["/items", "/focus", "/input"] : ["/items"]);
    expect((await send([{ op: "click", target: "role:button:Check" }], result.snapshot)).ok).toBe(true);
    expect(hits.at(-1)).toBe("/verified");
  },
);

test.each([
  ["key", [press("x", town)]],
  ["first entry", [fill]],
  ["later entry", [{ ...fill, target: street }, fill]],
] satisfies [string, Input["steps"]][])(
  "only the %s can use its dialog approval, even when focus asks the same question",
  async (_, steps) => {
    const { send, hits } = await site(`
    <input aria-label=Street><input aria-label=Town onfocus="ask('focus')" oninput="ask('input')">
    <script>function ask(origin) { if(confirm('Apply changes?')) fetch('/'+origin) }</script>`);
    const result = await send(
      steps.map((step, i) => (i === steps.length - 1 ? { ...step, dialog: "accept=Apply changes" } : step)),
    );
    expect(hits).toEqual(["/items", "/input"]);
    expect(result).toMatchObject({ ok: true, evidence: { dialog: 1, dialog_expected: 1 } });
  },
);

test("a field retains a bare key through check and wait, and submits the intended form once", async () => {
  const { send, hits } = await site(paired());
  const result = await send([
    fill,
    { op: "wait", target: street },
    { op: "check", target: town, value: "retained" },
    press("Enter"),
  ]);
  expect(result).toMatchObject({ ok: true, steps_completed: 4 });
  expect(hits).toEqual(["/items", "/input-town", "/key-town", "/submit"]);
});

test("standard autocomplete supports retention, validity, and named absence checks", async () => {
  const { send } = await site(
    "<input aria-label=Town autocomplete=street-address required><textarea></textarea>",
  );
  const result = await send([
    { ...fill, value: "1234567" },
    { op: "check", target: town, value: "retained" },
    { op: "check", target: town, value: "valid" },
    { op: "check", target: "text:Missing marker", value: "hidden" },
  ]);
  expect(result).toMatchObject({ ok: true, steps_completed: 4 });
});

test.each([
  "<input id=probe type=password>",
  "<input id=probe autocomplete=cc-number>",
  "<section data-pii><input id=probe></section>",
  "<section class=private-field><input id=probe></section>",
])("validity checks keep protected fields unavailable in %s", async (html) => {
  const { send } = await site(html, "", 'mask_selectors=[".private-field"]');
  const result = await send([{ op: "check", target: "css:#probe", value: "valid" }]);
  expect(result.ok).toBe(false);
  expect(result.error).toContain("non-sensitive form field");
});

test.each(["Tab", "Shift+Tab"])("a targeted %s may leave a native selection", async (key) => {
  const { send, hits } = await site(`<input onfocus="fetch('/previous')">
    <select aria-label=Colour onchange="fetch('/change')"><option>Red</option><option>Blue</option></select>
    <input onfocus="fetch('/next')">`);
  const result = await send([choose, press(key, choose.target)]);
  expect(result.ok).toBe(true);
  expect(hits).toEqual(["/items", "/change", key === "Tab" ? "/next" : "/previous"]);
});

test("a named label still fills its own field", async () => {
  const { send, hits } = await site(`<label for=town>Town</label><input id=town oninput="fetch('/right')">`);
  const result = await send([{ ...fill, target: "text:Town" }]);
  expect(result.ok).toBe(true);
  expect(hits).toEqual(["/items", "/right"]);
});

test.each(['onbeforeinput="cancel(event)"', 'onfocus="this.onbeforeinput=cancel"'])(
  "a native first edit stops at the validator (%s) before the retention check",
  async (handler) => {
    const { send, hits } = await site(
      paired(handler) +
        `
      <script>function cancel(e){e.preventDefault();if(e.isTrusted)fetch('/cancelled')}</script>`,
    );
    const result = await send([fill, { op: "check", target: town, value: "retained" }]);
    expect(hits).toEqual(["/items", "/cancelled"]);
    expect(result).toMatchObject({
      ok: false,
      steps_completed: 0,
      error: expect.stringMatching(/did not accept/),
    });
    expect(result.check_failed).toBeFalsy();
  },
);

test("a read-only field can still receive an explicit key without editing", async () => {
  const { send, hits } = await site(paired("readonly"));
  const result = await send([press("Enter", town)]);
  expect(result.ok).toBe(true);
  expect(hits).toEqual(["/items", "/key-town", "/submit"]);
});

test.each(["", "open", "closed"])(
  "a focused descendant cannot receive its container's key (%s)",
  async (kind) => {
    const attach = kind ? `host.attachShadow({mode:"${kind}"})` : "host";
    const { send, hits } = await site(`<div tabindex=0 id=host></div><script>
    const root = ${attach}; root.innerHTML = '<input onkeydown="fetch(&quot;/wrong&quot;)">';
    host.onfocus = () => root.querySelector("input").focus();
  </script>`);
    const result = await send([press("Enter", "css:#host")]);
    expect(hits).toEqual(["/items"]);
    expect(result.ok).toBe(false);
  },
);

test("a field in an open shadow root keeps its key after a first fill", async () => {
  const { send, hits } = await site(`<div id=host></div><script>
    host.attachShadow({ mode: 'open' }).innerHTML =
      '<input aria-label=Town oninput="fetch(&quot;/input&quot;)" onkeydown="fetch(&quot;/key&quot;)">';
  </script>`);
  const result = await send([fill, press("Enter")]);
  expect(result.ok).toBe(true);
  expect(hits).toEqual(["/items", "/input", "/key"]);
});

test("a custom control without hidden focus still accepts a targeted key", async () => {
  const { send, hits } = await site(
    `<order-button role=button tabindex=0 onkeydown="fetch('/right')">Save</order-button>`,
  );
  expect((await send([press("Enter", "role:button:Save")])).ok).toBe(true);
  expect(hits).toEqual(["/items", "/right"]);
});

test("a filled range field can still receive Tab to leave the control", async () => {
  const { send, hits } =
    await site(`<input aria-label=Speed type=range value=17 oninput="fetch('/input')" onkeydown="fetch('/key')">
    <button onfocus="fetch('/next')">Next</button>`);
  const result = await send([{ ...fill, target: "role:slider:Speed", value: "20" }, press("Tab")]);
  expect(result.ok).toBe(true);
  expect(hits).toEqual(["/items", "/input", "/key", "/next"]);
});

test.each(["?view=one", "/other", "#/other"])(
  "a later framed edit rechecks the parent address %s",
  async (url) => {
    const { send, hits, view } = await site(
      "<input aria-label=Street><iframe src=/frame></iframe>",
      `<input aria-label=Town onfocus="parent.history.pushState(null,'','${url}')" oninput="fetch('/input')">`,
    );
    const scope = view?.match(/(f\d+) iframe/)?.[1];
    expect(scope).toBeDefined();
    const result = await send([
      { ...fill, target: street },
      { ...fill, scope },
    ]);
    const allowed = url.startsWith("?");
    expect(hits).toEqual(allowed ? ["/items", "/frame", "/input"] : ["/items", "/frame"]);
    expect(result).toMatchObject({ ok: allowed, steps_completed: allowed ? 2 : 1 });
  },
);

test.each([
  ['onbeforeinput="other.focus()"', [fill]],
  ['onbeforeinput="queueMicrotask(()=>other.focus())"', [fill]],
  ['onfocus="this.onbeforeinput=()=>other.focus()"', [fill]],
  ['onfocus="window.onbeforeinput=()=>queueMicrotask(()=>other.focus())"', [fill]],
  ['onfocus="document.onbeforeinput=()=>other.focus()"', [fill]],
  ["onbeforeinput=\"location.hash='#/other'\"", [fill]],
  ["onbeforeinput=\"this.setAttribute('aria-label','Other')\"", [fill]],
  ['onkeydown="queueMicrotask(()=>other.focus())"', [press("x", town)]],
  ['onkeypress="other.focus()"', [press("x", town)]],
  ['onfocus="window.onkeydown=()=>other.focus()"', [press("Enter", town)]],
  ['onkeydown="other.focus()"', [fill, press("Enter")]],
  ['onkeydown="other.focus()"', [fill, press("Enter", town)]],
  ['onkeydown="other.focus()"', [{ ...fill, value: "" }]],
] satisfies [string, Input["steps"]][])(
  "a redirect during native delivery stops the default action (%s, %j)",
  async (handler, steps) => {
    const { send, hits, db } = await site(
      `${paired(handler)}<button onclick="fetch('/later')">Next</button>`,
    );
    const result = await send([...steps, { op: "click", target: "role:button:Next" }]);
    const completed = steps.length - 1;
    expect(hits.filter((hit) => !hit.startsWith("/key-"))).toEqual(
      completed ? ["/items", "/input-town"] : ["/items"],
    );
    expect(hits).not.toContain("/key-other");
    expect(result).toMatchObject({ ok: false, steps_completed: completed });
    expect(readRun(db, "trial").at(-1)).toMatchObject({ kind: "observation", error: "execution", completed });
  },
);

test("changing only the query while editing still allows the intended native submission", async () => {
  const { send, hits } = await site(`<form action="/items">
    <input name=town aria-label=Town onbeforeinput="history.pushState(null,'','?editing')">
  </form>`);
  const result = await send([fill, press("Enter")]);
  expect(result).toMatchObject({ ok: true, steps_completed: 2 });
  expect(hits).toEqual(["/items", "/items?town=East"]);
});

test("pre-input fill failure with zero steps and no request halts as unsent without locking the record", async () => {
  const { send, db, hits } = await site(
    `<input aria-label=Broken onfocus="this.readOnly=true"><input aria-label=Town oninput="fetch('/saved')">`,
  );
  const failed = await send([{ op: "fill", target: "role:textbox:Broken", value: "x" }]);
  expect(failed).toMatchObject({ ok: false, steps_completed: 0, halted: "unsent" });
  expect(readRun(db, "trial").at(-1)).toMatchObject({ kind: "observation", error: "halted", completed: 0 });
  const recovered = await send([fill], failed.snapshot);
  expect(recovered.ok, recovered.error ?? "").toBe(true);
  expect(hits).toEqual(["/items", "/saved"]);
});

test("fill supports segmented MM/DD/YYYY input and spinbutton date pickers", async () => {
  const { send, hits } = await site(`
    <input id=seg6 aria-label="Date V6" value="MM/DD/YYYY">
    <div id=seg7 role="group" aria-label="Date V7">
      <span role="spinbutton" contenteditable="true" aria-label="Month">MM</span>/
      <span role="spinbutton" contenteditable="true" aria-label="Day">DD</span>/
      <span role="spinbutton" contenteditable="true" aria-label="Year">YYYY</span>
    </div>
    <button id=verify>Check</button>
    <script>
      verify.onclick = () => {
        const v7 = [...seg7.querySelectorAll("[role=spinbutton]")].map(s => s.textContent).join("/");
        fetch("/result?v=" + encodeURIComponent(seg6.value + "|" + v7));
      };
      let sec = 0, buf = "";
      const parts = ["MM", "DD", "YYYY"], ranges = [[0, 2], [3, 5], [6, 10]];
      const selSec = i => { sec = i; seg6.setSelectionRange(ranges[i][0], ranges[i][1]); };
      seg6.addEventListener("focus", () => selSec(0));
      seg6.addEventListener("select", () => { if (seg6.selectionStart === 0 && seg6.selectionEnd === seg6.value.length) selSec(0); });
      seg6.addEventListener("beforeinput", e => {
        e.preventDefault();
        if (!e.data || !/^\\d$/.test(e.data)) return;
        buf += e.data;
        const max = sec === 2 ? 4 : 2;
        parts[sec] = buf.padStart(max, "0").slice(-max);
        seg6.value = parts.join("/");
        if (buf.length >= max) { buf = ""; selSec(Math.min(2, sec + 1)); }
        else selSec(sec);
      });
      for (const sp of seg7.querySelectorAll("[role=spinbutton]")) {
        sp.addEventListener("focus", () => {
          const r = document.createRange(); r.selectNodeContents(sp.firstChild);
          const s = getSelection(); s.removeAllRanges(); s.addRange(r);
        });
        let b7 = "";
        sp.addEventListener("beforeinput", e => {
          e.preventDefault();
          if (!e.data || !/^\\d$/.test(e.data)) return;
          b7 += e.data;
          sp.textContent = b7;
        });
      }
    </script>`);
  const r1 = await send([{ op: "fill", target: "role:textbox:Date V6", value: "03/15/2026" }]);
  expect(r1.ok, r1.error ?? "").toBe(true);
  const r2 = await send([{ op: "fill", target: "css:#seg7", value: "04/20/2027" }], r1.snapshot);
  expect(r2.ok, r2.error ?? "").toBe(true);
  const r3 = await send([{ op: "click", target: "role:button:Check" }], r2.snapshot);
  expect(r3.ok, r3.error ?? "").toBe(true);
  expect(hits.at(-1)).toBe("/result?v=03%2F15%2F2026%7C04%2F20%2F2027");
});
