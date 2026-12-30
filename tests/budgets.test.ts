import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { expect, onTestFinished, test } from "vitest";

function inspect(files: Record<string, string>) {
  return spawnSync(process.execPath, ["scripts/check-budgets.ts", "--inspect-files"], {
    input: JSON.stringify(files),
    encoding: "utf8",
    timeout: 10000,
  });
}
test("production comments need a reason for suppressions and citations for rules", () => {
  const result = inspect({
    "src/core/bad.ts":
      "// Workaround for now\n// Never replay.\n// @ts-ignore\n// ADR-9999\nconst x = false;",
    "src/core/valid.ts": '// Never replay (ADR-0005).\nconst text="// hack";',
  });
  expect(result.status).toBe(1);
  for (const word of ["shortcut", "uncited", "suppression", "ADR-9999"])
    expect(result.stderr).toContain(word);
  expect(result.stderr).not.toContain("valid.ts");
});
test("hollow tests, constants, nulls and mock checks are distinct from behavior and asserting helpers", () => {
  const result = inspect({
    "tests/example.test.ts": `
 function verified(value){expect(value).toEqual("open");}
 const useHelper=()=>verified(run());
 test("unchecked",()=>run());
 it("constant",()=>expect(true).toBe(true));
 test("exists",()=>expect(run()).not.toBeNull());
 test.each([1,2])("calls",()=>expect(fake).toHaveBeenCalled());
 test("helper",()=>useHelper());
 test("raises",()=>expect(()=>run()).toThrow("error"));
 test("result",()=>expect(run()).toBe(true));
 `,
  });
  expect(result.status).toBe(1);
  for (const word of ["unchecked", "constant", "exists", "calls"]) expect(result.stderr).toContain(word);
  for (const word of ["helper", "raises", "result"]) expect(result.stderr).not.toContain(word);
});
test("public checks reject secrets and unknown hosts without printing their contents", () => {
  const result = inspect({
    "docs/public.md": `https://${["private", "cloud"].join(".")}`,
    "src/core/probe.ts": `const password="${"Z".repeat(40)}"`,
    "docs/example.md": "https://app.example.test",
  });
  expect(result.status).toBe(1);
  expect(result.stderr).toContain("docs/public.md");
  expect(result.stderr).toContain("src/core/probe.ts");
  expect(result.stderr).not.toContain("docs/example.md");
  expect(result.stderr).not.toContain("Z".repeat(40));
});

test("budget limits act as upper bounds and allow lower comment and patch counts", () => {
  const cwd = mkdtempSync(join(tmpdir(), "budgets-"));
  onTestFinished(() => rmSync(cwd, { recursive: true, force: true }));
  for (const dir of ["docs/adr", "src", "tests"]) mkdirSync(join(cwd, dir), { recursive: true });
  writeFileSync(join(cwd, "src/clean.ts"), "export const ok = true;\n");
  expect(spawnSync("git", ["init", "-q"], { cwd }).status).toBe(0);
  expect(spawnSync("git", ["add", "src/clean.ts"], { cwd }).status).toBe(0);
  const result = spawnSync(process.execPath, [resolve("scripts/check-budgets.ts")], {
    cwd,
    encoding: "utf8",
    timeout: 10000,
  });
  expect(result.status, result.stderr).toBe(0);
  expect(result.stderr).not.toContain("Lower ");
});
