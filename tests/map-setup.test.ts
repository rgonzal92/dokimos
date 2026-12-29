import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, truncateSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { beforeEach, expect, test } from "vitest";

let cwd: string;
beforeEach(() => {
  cwd = mkdtempSync(join(tmpdir(), "map-setup-"));
  mkdirSync(join(cwd, ".dokimos"), { mode: 0o700 });
  writeFileSync(
    join(cwd, ".dokimos/config.toml"),
    '[app]\nbase_url="https://app.test"\n[[repos]]\nid="ui"\nrole="frontend"\nroot="ui"\n',
    { mode: 0o600 },
  );
  return () => rmSync(cwd, { recursive: true, force: true });
});
const sync = (...args: string[]) => map("sync", ...args);
function map(...args: string[]) {
  return spawnSync(process.execPath, [resolve("src/surface/cli.ts"), "map", ...args], {
    cwd,
    encoding: "utf8",
    env: { HOME: cwd, PATH: `${cwd}:${process.env.PATH}` },
  });
}
test("setup reports offline sources as Gaps with the saved Generation", () => {
  const result = sync("--json");
  expect(result.status, result.stderr).toBe(0);
  expect(JSON.parse(result.stdout)).toMatchObject({
    status: "synced",
    generation: expect.stringMatching(/^[a-f0-9]{64}$/),
    report: expect.stringContaining("Gap: Source 1 (ui) offline"),
  });
});
test("setup reports only historical coverage on indexing failure while standalone sync fails", () => {
  const { generation } = JSON.parse(sync("--json").stdout);
  mkdirSync(join(cwd, "ui/.git"), { recursive: true });
  const result = sync("--json");
  expect(result.status, result.stderr).toBe(0);
  expect(JSON.parse(result.stdout)).toEqual({ status: "historical", generation });
  expect(sync().status).toBe(1);
});
test.each(["map.db", "ledger.db", "state.db"])("a damaged or unmigrated %s blocks setup", (file) => {
  writeFileSync(join(cwd, ".dokimos", file), "invalid", { mode: 0o600 });
  mkdirSync(join(cwd, "ui/.git"), { recursive: true });
  const result = sync("--json");
  expect(result.status).toBe(1);
  expect(JSON.parse(result.stdout)).toEqual({ status: "blocked" });
});
test("a competing sync reports the winning Generation even for identical inputs", () => {
  mkdirSync(join(cwd, "ui"));
  writeFileSync(
    join(cwd, "git"),
    `#!/bin/sh
cd "$HOME"
if mkdir running 2>/dev/null; then
  "${process.execPath}" "${resolve("src/surface/cli.ts")}" map sync --json > winner
fi
exit 0
`,
    { mode: 0o700 },
  );
  const result = sync("--json");
  const winner = JSON.parse(readFileSync(join(cwd, "winner"), "utf8"));
  expect(winner.status).toBe("synced");
  expect(result.status, result.stderr).toBe(0);
  expect(JSON.parse(result.stdout)).toEqual({ status: "conflict", generation: winner.generation });
});
test("setup stops when the Ledger becomes unsafe during indexing", () => {
  mkdirSync(join(cwd, "ui"));
  writeFileSync(
    join(cwd, "git"),
    `#!/bin/sh
chmod 666 "$HOME/.dokimos/ledger.db"
exit 0
`,
    { mode: 0o700 },
  );
  const result = sync("--json");
  expect(result.status).toBe(1);
  expect(JSON.parse(result.stdout)).toEqual({ status: "blocked" });
});

test("oversized inputs leave both sources indexed and identify only the eligible file", () => {
  writeFileSync(join(cwd, ".dokimos/config.toml"), '[[repos]]\nid="second"\nrole="backend"\nroot="other"\n', {
    flag: "a",
  });
  mkdirSync(join(cwd, "ui/data"), { recursive: true });
  mkdirSync(join(cwd, "other"));
  writeFileSync(join(cwd, "ui/view.tsx"), 'const view = <Route path="/view" element={<Home/>}/>;');
  writeFileSync(join(cwd, "other/server.ts"), "export const x=1");
  for (const name of ["ui/data/huge.json", "other/seed.sql", "ui/private.json"]) {
    const path = join(cwd, name);
    writeFileSync(path, "");
    truncateSync(path, 33 * 1024 * 1024);
  }
  const result = sync();
  expect(result.status, result.stderr).toBe(0);
  const setup = JSON.parse(sync("--json").stdout);
  expect(setup.status).toBe("synced");
  for (const output of [result.stdout, setup.report]) {
    expect(output).toMatch(/pages=1/);
    expect(output).toContain("Source 1 files=1");
    expect(output).toContain("Source 2 files=1");
    expect(output).toMatch(/Note: Source 1 .*data\/huge.json.*32 MiB/);
    expect(output).not.toMatch(/seed.sql|private.json/);
    expect(output).not.toContain(cwd);
  }
});

test("oversized path summaries stay bounded and omitted files can be reviewed", () => {
  mkdirSync(join(cwd, "ui"));
  for (let i = 0; i < 22; i++) {
    const path = join(cwd, "ui", i === 0 ? "a space.json" : `data${i}.json`);
    writeFileSync(path, "");
    truncateSync(path, 32 * 1024 * 1024 + 1);
  }
  const report = sync().stdout;
  expect(report.match(/over 32 MiB/g)).toHaveLength(20);
  expect(report).toContain("2 more oversized paths omitted");
  const details = map("unresolved", "--source", "1", "--files");
  expect(details.status, details.stderr).toBe(0);
  expect(details.stdout.match(/over 32 MiB/g)).toHaveLength(22);
  expect(details.stdout).toContain("[withheld]");
  expect(report + details.stdout).not.toContain("a space.json");
});
