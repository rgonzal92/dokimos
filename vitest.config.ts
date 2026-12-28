import { defineConfig } from "vitest/config";

const readers = [
  "tests/lookup-*.test.ts",
  "tests/zod.test.ts",
  "tests/ts-hidden.test.ts",
  "tests/store.test.ts",
  "tests/store-navigation.test.ts",
  "tests/sync-knowledge.test.ts",
  "tests/telemetry.test.ts",
];
const all = ["tests/**/*.{test,spec}.ts"];
const browser = ["tests/browser-*.test.ts", "tests/e2e*.test.ts"];
const mcp = ["tests/mcp*.test.ts", "tests/guard*.test.ts", "tests/runtime*.test.ts"];
const group = process.env.DOKIMOS_TEST_GROUP;
if (group && !["browser", "mcp", "remaining", "extra"].includes(group)) throw Error("Unexpected test group");
const parallel = {
  extends: true,
  test: {
    name: "parallel",
    include: group === "browser" ? browser : group === "mcp" ? mcp : all,
    exclude: group === "remaining" ? [...readers, ...browser, ...mcp] : readers,
  },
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
    projects: group === "extra" ? [isolated] : group ? [parallel] : [parallel, isolated],
  },
});
