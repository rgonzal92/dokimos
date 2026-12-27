import { parse } from "valibot";
import { expect, test } from "vitest";
import {
  act,
  codeSymbol,
  effect,
  fieldState,
  finding,
  hasUnknown,
  locator,
  mapQuery,
  outcome,
  packageImport,
  qualify,
  reset,
  settingKey,
  snapshot,
} from "../src/core/models.ts";

test("a batch cannot use a Ref from a different Snapshot", () => {
  const batch = { steps: [{ op: "click", target: "e1", scope: "f2" }], snapshot_id: "s5" };
  expect(qualify(parse(act, batch)).steps[0]).toMatchObject({ target: "s5:e1", scope: "s5:f2" });
  expect(() => qualify(parse(act, { ...batch, scope: "s4:f2" }))).toThrow("different snapshot");
  expect(() => qualify(parse(act, { steps: batch.steps }))).toThrow("Add snapshot_id");
  expect(() => parse(act, { ...batch, extra: true })).toThrow();
});
test("stored locators and findings preserve their legacy defaults", () => {
  expect(parse(locator, { page_id: 3, intent: "save" })).toMatchObject({ frame_chain: "", aria_role: null });
  expect(parse(finding, { route: "/home", title: "Empty", symptom: "No orders" })).toMatchObject({
    severity: "medium",
    ticket_key: null,
  });
});

test("unresolved conditions are distinguished from nullish coalescing", () => {
  const read = parse(effect, {
    line: 1,
    action: "reads",
    subject: "refresh",
    storage: "sessionStorage",
    when: "x ?? y",
  });
  expect(settingKey(read)).toBe("sessionStorage:refresh");
  expect(hasUnknown(read)).toBe(false);
  expect(hasUnknown({ ...read, when: "?" })).toBe(true);
  expect(settingKey({ ...read, subject: "?" })).toBe("");
});
test("tool requests are strict and retain their default limits", () => {
  expect(parse(snapshot, {}).max_lines).toBe(120);
  expect(parse(reset, {}).reload_auth).toBe(true);
  expect(parse(mapQuery, { mode: "context" })).toMatchObject({ top: 10, details: false });
  expect(() => parse(mapQuery, { mode: "sync" })).toThrow();
  expect(() => parse(fieldState, { type: "number", value: "secret" })).toThrow();
});

test("legacy symbol data retains field offsets, dependency bindings and empty collections", () => {
  const symbol = parse(codeSymbol, {
    kind: "component",
    name: "Order",
    line: 1,
    control_rules: [[0, 1, [12], "text", "form"]],
    effects: [{ line: 3, action: "reads", subject: "sort" }],
  });
  expect(symbol.control_rules[0]).toEqual([0, 1, [12], "text", "form"]);
  expect(symbol.effects[0]?.storage).toBe("");
  expect(symbol.controls).toEqual([]);
  expect(packageImport("react#useEffect")).toBe(true);
  expect(packageImport("@/orders#save")).toBe(false);
});
test("a browser response without an observation cannot imply success", () => {
  expect(parse(outcome, {}).result).toBeNull();
  const result = {
    ok: false,
    steps_completed: 2,
    current_url: "/orders",
    checks: [
      {
        case: "a",
        attempt: 1,
        batch: "b",
        completed: 1,
        screenshot: null,
        error: null,
        counts: null,
        duration_ms: 3,
        errors_observed: [],
      },
    ],
  };
  expect(parse(outcome, { result }).result).toMatchObject({ ...result, auth_expired: false });
  expect(() => parse(outcome, { result: { ...result, ok: "yes" } })).toThrow();
});
