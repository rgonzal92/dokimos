import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { expect, test } from "vitest";
import { buildHash } from "../src/core/build.ts";
import { VERSION } from "../src/version.ts";

test("the Python launcher and TypeScript runtime report the same shipped build", () => {
  const python = execFileSync(
    "python3",
    ["-IS", "-c", "import runpy; print(runpy.run_path('lib/dokimos/core/build.py')['build_hash']())"],
    { encoding: "utf8" },
  );
  expect(buildHash()).toBe(python.trim());
  expect(VERSION).toBe(JSON.parse(readFileSync("package.json", "utf8")).version);
});
