import { readFileSync } from "node:fs";
import { LINE_LIMIT } from "./check-release.ts";
import { measure, workingFiles } from "./measure.ts";

const countOnly = process.argv[2] === "--count";
const files: Record<string, string> =
  countOnly || process.argv[2] === "--inspect-files" ? JSON.parse(readFileSync(0, "utf8")) : workingFiles();
const total = Object.entries(files).reduce(
  (sum, [name, source]) => sum + measure(name, source, !countOnly),
  0,
);
if (countOnly) console.log(total);
else {
  console.log(`TypeScript lines ${total} / ${LINE_LIMIT}`);
  if (total > LINE_LIMIT) process.exitCode = 1;
}
