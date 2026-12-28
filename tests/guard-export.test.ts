import { resolve } from "node:path";
import { expect, test } from "vitest";
import { decide } from "../src/hooks/decide.ts";

const launcher = `"${resolve("scripts/dokimos")}" "/tmp/dokimos-guard-export" "${resolve(".")}"`;
const draft = `${launcher} export spec R1`;

test.each([
  [draft, "allow"],
  [`${draft} --case C1`, "allow"],
  ["dokimos export spec R1 --out tests/orders.spec.ts", "ask"],
  [`${draft} --out "my tests/order.spec.ts"`, "ask"],
  [`${draft} --out=tests/orders.spec.ts --overwrite`, "ask"],
  [`${draft} --overwrite`, "ask"],
  [`env ${draft} --out .dokimos/exports/../../order.spec.ts`, "ask"],
  [`${draft} --out=tests/c.spec.ts && acli jira workitem edit EX-123`, "deny"],
  [`${draft} --overwrite --out console-raw.spec.ts`, "deny"],
])("checks export permissions across the whole command %s", async (command, expected) => {
  const result = await decide({ tool_name: "Bash", tool_input: { command } });
  expect(result?.[0]).toBe(expected);
});
