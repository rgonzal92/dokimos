import { defineConfig } from "vitest/config";

const readers = [
  "tests/lookup-*.test.ts",
  "tests/zod.test.ts",
  "tests/ts-hidden.test.ts",
  "tests/store.test.ts",
  "tests/store-navigation.test.ts",
  "tests/sync-knowledge.test.ts",
];
const all = ["tests/**/*.{test,spec}.ts"];
const windows = ["tests/browser-*.test.ts", "tests/ui-check-validation.test.ts"];
const workflows = ["tests/e2e*.test.ts"];
const mcp = ["tests/mcp*.test.ts", "tests/guard*.test.ts", "tests/runtime*.test.ts"];
const essential = [
  ...mcp,
  ...workflows,
  "tests/release.test.ts",
  "tests/budgets.test.ts",
  "tests/quality.test.ts",
];
const group = process.env.DOKIMOS_TEST_GROUP;
if (group && !["browser", "mcp", "remaining", "extra", "essential"].includes(group))
  throw Error("Unexpected test group");
const parallel = {
  extends: true,
  test: {
    name: "parallel",
    include:
      group === "essential" ? essential : group === "browser" ? workflows : group === "mcp" ? mcp : all,
    exclude:
      group === "essential"
        ? []
        : group === "remaining"
          ? [...readers, ...windows, ...workflows, ...mcp]
          : [...readers, ...windows],
  },
};
const visible = {
  extends: true,
  test: { name: "browser", include: windows, globalSetup: ["scripts/display.ts"] },
};
// Keep the real 250 ms process deadline independent of competing test workers.
const isolated = {
  extends: true,
  test: { name: "readers", include: readers, sequence: { groupOrder: 1 }, maxWorkers: 1 },
};
export default defineConfig({
  test: {
    setupFiles: ["tests/temporary-home.ts"],
    fileParallelism: true,
    maxWorkers: 2,
    projects:
      group === "extra"
        ? [isolated]
        : group === "browser"
          ? [visible, parallel]
          : group
            ? [parallel]
            : [visible, parallel, isolated],
  },
});
