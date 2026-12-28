import assert from "node:assert/strict";

const fields = ["Town", "Street", "House", "Colour", "Item"];
const extra = Array.from({ length: 40 }, (_, i) => `<button>Other ${i}</button>`).join("");
const form = fields.map((name) => `<input aria-label="${name}">`).join("");
const rows = Array.from(
  { length: 100 },
  (_, i) => `<tr><td>Order ${i}</td><td><button onclick="fetch('/hit/${i}')">Select</button></td></tr>`,
).join("");
export const tasks = {
  form: `${form}<button onclick="fetch([...document.querySelectorAll('input')].every(e=>e.value==='FictionalEntry')?'/hit/form':'/hit/wrong')">Submit</button>${extra}`,
  records: `<input aria-label="Filter" oninput="for(const row of document.querySelectorAll('tr')) row.hidden=row.cells[0].textContent!==this.value"><table>${rows}</table>`,
  rename: `<button data-testid="apply" onclick="fetch('/hit/'+this.innerText);this.textContent='Remove'">Apply</button>${extra}`,
};
type Call = (tool: string, args: object, refused?: boolean) => Promise<string>;
function ref(text: string, label: string) {
  const id = text.match(/snapshot=(s\d+)/)?.[1];
  const raw = text.match(new RegExp(`(e\\d+) ${label}\\b`))?.[1];
  assert(id && raw, `Expected ${label}`);
  return `${id}:${raw}`;
}
export async function task(call: Call, key: keyof typeof tasks, hits: string[]) {
  const act = async (steps: object[]) => JSON.parse(await call("browser_act", { steps })).snapshot as string;
  const initial = await act([{ op: "goto", target: `/${key}` }]);
  if (key === "form") {
    const entry = fields.map((name) => ({
      op: "fill",
      target: ref(initial, `textbox ${name}`),
      value: "FictionalEntry",
    }));
    const text = await act([...entry, { op: "click", target: ref(initial, "button Submit") }]);
    assert(!text.includes("FictionalEntry"));
    assert.deepEqual(hits, ["form"]);
  } else if (key === "records") {
    const text = await act([{ op: "fill", target: ref(initial, "textbox Filter"), value: "Order 42" }]);
    assert.match(text, /Order 42/);
    assert.equal(text.match(/button Select/g)?.length, 1);
    await act([{ op: "click", target: ref(text, "button Select") }]);
    assert.deepEqual(hits, ["42"]);
  } else {
    await act([{ op: "click", target: ref(initial, "button Apply"), save_as: "apply" }]);
    const stop = await call("browser_act", { steps: [{ op: "click", target: "apply" }] }, true);
    assert.equal(JSON.parse(stop).steps_completed, 0);
    assert.match(await call("browser_snapshot", {}), /button Remove/);
    assert.deepEqual(hits, ["Apply"]);
  }
}
