import { expect, test } from "vitest";
import { project } from "../src/codemap/ts/index.ts";

function declarations(source: string) {
  return project("/virtual", new Map([["view.tsx", source]])).extract("view.tsx");
}
test("source controls preserve labels, form handlers, frame selectors and destination names", () => {
  const results = declarations(`function Edit(){
    function save(){}
    return <form onSubmit={save}>
      <h1>Edit order</h1><Link to="/orders">Orders</Link>
      <input type="number" id="units" />
      <label htmlFor="units">Total units</label>
      <label>Receive alerts<input type="checkbox"/></label>
      <button data-testid="save-it">Save</button>
      <button aria-label={computed}>Ignore</button>
      <iframe title="Order editor"/>
    </form>
  }`);
  const edit = results.find((s) => s.name === "Edit");
  expect(edit?.controls).toMatchObject([
    [{ aria_name: "Edit order", aria_role: "heading" }, ""],
    [{ aria_name: "Total units", aria_role: "spinbutton", stable_selector: "#units" }, ""],
    [{ aria_name: "Receive alerts", aria_role: "checkbox" }, ""],
    [{ aria_name: "Save", test_id: "save-it" }, "Edit.onSubmit → save"],
  ]);
  expect(edit?.frames).toEqual(['iframe[title="Order editor"]']);
  expect(edit?.issues).toContain("dynamic control or unsafe identity");
  expect(edit?.links).toEqual([["Orders", "/orders"]]);
  expect(edit?.headings).toEqual(["Edit order"]);
  expect(results.filter((s) => s.kind === "ui_text").map((s) => s.name)).toContain("Total units");
});
test("HTML, register and schema bounds keep required conditions, checkbox states and length units", () => {
  const results = declarations(`function Form(){
   const schema=z.object({name:z.string().min(2).max(12),note:z.string().regex(/abc/).optional()});
   const details=register("details",{required:true,maxLength:{value:20}});
   return <form id="signup">
     <input type="number" name="count" required={enabled} min="-2" max={12} step="0.5"/>
     <input name="day" type="date" min="2026-02-28" max="2026-02-29" />
     <input name="zip" pattern="[0-9]+" minLength={2} required={false}/>
   </form>
 }`);
  const item = results.find((s) => s.name === "Form");
  expect(item?.rules).toEqual([
    ["name", "min", "2"],
    ["name", "max", "12"],
    ["name", "required", ""],
    ["note", "regex", "/abc/"],
    ["details", "required", ""],
    ["details", "max", "20"],
    ["count", "type", "number"],
    ["count", "required", "if enabled"],
    ["count", "min", "-2"],
    ["count", "max", "12"],
    ["count", "step", "0.5"],
    ["day", "min", "2026-02-28"],
    ["zip", "pattern", "[0-9]+"],
    ["zip", "min", "2"],
  ]);
  expect(item?.control_rules).toContainEqual([12, 14, [1], "", "signup"]);
});

test("explicit accepted and refused bounds exclude ordinary display comparisons", () => {
  const results = declarations(`
   function validCount(count:number){return Number.isInteger(count)&&1<=count&&count<60}
   function save(count:number){if(count>10)throw new Error("Too many"); return store(count)}
   function format(count:number){return count<10?"Small":"Large"}
 `);
  expect(results.find((i) => i.name === "validCount")?.rules).toEqual([
    ["count", "int", ""],
    ["count", "min", "1"],
    ["count", "LessThan", "60"],
  ]);
  expect(results.find((i) => i.name === "save")?.rules).toEqual([["count", "max", "10"]]);
  expect(results.find((i) => i.name === "format")?.rules).toEqual([]);
});

test("string unions, enum declarations and offered choices stay with their consuming field", () => {
  const items = declarations(`
    enum Role {Operator="Operator",Admin="Administrator"}
    type Fields={plan:"Basic"|"Free trial"|"Premium";role:Role;other:string};
    function Edit({plan,role}:Fields){
      return <select name="location"><option value="">Choose</option><option>Austin</option><option>Paris</option></select>;
    }`);
  expect(items.find((i) => i.name === "Edit")?.rules).toEqual(
    expect.arrayContaining([
      ["location", "enum", "Austin|Paris"],
      ["plan", "enum", "Basic|Free trial|Premium"],
      ["role", "enum", "Operator|Administrator"],
    ]),
  );
});

test("a locally named schema remains reachable from the function that parses its values", () => {
  const items = declarations(
    `function Checkout({values}){const formSchema=z.object({seats:z.number().min(2)});formSchema.parse(values);return <main/>}`,
  );
  expect(items.find((i) => i.name === "Checkout")?.refs).toContainEqual(["call", "formSchema"]);
  expect(items.find((i) => i.name === "formSchema")?.rules).toEqual([
    ["seats", "min", "2"],
    ["seats", "required", ""],
  ]);
});
