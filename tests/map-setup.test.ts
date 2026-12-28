import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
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
function sync(...args: string[]) {
  return spawnSync(process.execPath, [resolve("src/surface/cli.ts"), "map", "sync", ...args], {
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
