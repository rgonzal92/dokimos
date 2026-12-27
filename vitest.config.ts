import { defineConfig } from "vitest/config";

const readers = [
  "tests/lookup-*.test.ts",
  "tests/ts-hidden.test.ts",
  "tests/store.test.ts",
  "tests/store-navigation.test.ts",
  "tests/sync-knowledge.test.ts",
];

export default defineConfig({
  test: {
    setupFiles: ["tests/temporary-home.ts"],
    fileParallelism: true,
    maxWorkers: 2,
    projects: [
      { extends: true, test: { name: "parallel", include: ["tests/**/*.{test,spec}.ts"], exclude: readers } },
      // Keep the real 250 ms process deadline independent of competing test workers.
      {
        extends: true,
        test: { name: "readers", include: readers, sequence: { groupOrder: 1 }, maxWorkers: 1 },
      },
    ],
  },
});
