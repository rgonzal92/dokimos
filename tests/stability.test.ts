import * as v from "valibot";
import { expect, test } from "vitest";
import { exceeded, stabilityResult } from "../src/core/stability.ts";

const limit = {
  cls_score: 0.1,
  shift_count: 1,
  roles: ["region"],
  max_blocking_ms: 500,
  freeze_count: 1,
  gap: "",
};
test("both browser stability limits are strict", () => {
  expect(exceeded(v.parse(stabilityResult, limit))).toBe(false);
  expect(exceeded(v.parse(stabilityResult, { ...limit, cls_score: 0.100001 }))).toBe(true);
  expect(exceeded(v.parse(stabilityResult, { ...limit, max_blocking_ms: 500.01 }))).toBe(true);
});

test.each([
  { text: "value" },
  { roles: ["private345"] },
  { roles: ["main", "img", "p", "section"] },
  { roles: ["#id"] },
  { gap: "frame text" },
  { shift_count: 1000 },
  { freeze_count: 1.5 },
  { max_blocking_ms: 199 },
  { shift_count: 0 },
  { freeze_count: 0 },
  { cls_score: Infinity },
])("rejects malformed isolated evidence %j", (fields) => {
  expect(v.safeParse(stabilityResult, { ...limit, ...fields }).success).toBe(false);
});
