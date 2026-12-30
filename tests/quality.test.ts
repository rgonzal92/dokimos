import { spawnSync } from "node:child_process";
import { expect, test } from "vitest";

test("production checks reject raw SQL outside storage, large functions and unregistered layers", () => {
  const files = {
    "src/core/query.ts": 'const q="SELECT 1";',
    "src/core/txn.ts": 'db.exec("BEGIN IMMEDIATE");',
    "src/core/bad.ts": `const q = "SELECT name FROM users";
read.pragma("user_version");
function a(x,y,z,a,b,c,d){\n${"action();\n".repeat(42)}}
function b(){\n${"if (x) action();\n".repeat(10)}}`,
    "src/core/long.ts": "// text\n".repeat(501),
    "src/other/test.ts": "export const n=1",
    "src/core/guide.ts": 'const note="Select a test case.";',
    "src/store/good.ts": 'db.prepare("SELECT name FROM users")',
  };
  const result = spawnSync(process.execPath, ["scripts/check-source.ts", "--inspect-files"], {
    input: JSON.stringify(files),
    encoding: "utf8",
    timeout: 5000,
  });
  expect(result.status).toBe(1);
  for (const reason of [
    "SQL",
    "query.ts",
    "txn.ts",
    "database access",
    "parameters",
    "branches",
    "code lines",
    "500 lines",
    "layer",
  ])
    expect(result.stderr).toContain(reason);
  expect(result.stderr).not.toMatch(/good\.ts|guide\.ts/);
});
