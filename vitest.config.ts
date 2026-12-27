import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    include: ["tests/**/*.{test,spec}.ts"],
    setupFiles: ["tests/temporary-home.ts"],
    fileParallelism: true,
    maxWorkers: 2,
  },
});
