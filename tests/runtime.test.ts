import { execFileSync, spawnSync } from "node:child_process";
import {
  chmodSync,
  copyFileSync,
  cpSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readFileSync,
  renameSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, test } from "vitest";
import { setup, verifyRuntime } from "../src/store/runtime.ts";

test("a substituted native binary cannot be loaded from a runtime", ({ onTestFinished }) => {
  const root = mkdtempSync(join(tmpdir(), "dokimos-native-"));
  onTestFinished(() => rmSync(root, { recursive: true }));
  const folder = "node_modules/better-sqlite3/prebuilds";
  mkdirSync(join(root, folder), { recursive: true });
  const file = join(folder, `linux-${process.arch}.node`);
  const target = join(root, file);
  copyFileSync(file, target);
  expect(verifyRuntime(root)).toBe(target);
  writeFileSync(target, "substitute");
  expect(() => verifyRuntime(root)).toThrow("SQLite");
});

test("setup does not write to plugin data before lock approval", ({ onTestFinished }) => {
  const root = mkdtempSync(join(tmpdir(), "dokimos-setup-"));
  onTestFinished(() => rmSync(root, { recursive: true }));
  const data = join(root, "private");
  const project = join(root, "app");
  mkdirSync(project);
  const call = (...args: string[]) =>
    spawnSync(process.execPath, ["scripts/node-runtime.mjs", data, project, ...args], { encoding: "utf8" });
  expect(call("--check").stdout).toMatch(/^APPROVAL_REQUIRED [0-9a-f]{64}\n$/);
  expect(call("--install", "bad").status).toBe(1);
  expect(existsSync(data)).toBe(false);
});

test("setup cannot publish an interrupted copy or reuse changed runtime files", ({ onTestFinished }) => {
  const root = mkdtempSync(join(tmpdir(), "dokimos-bootstrap-"));
  onTestFinished(() => rmSync(root, { recursive: true }));
  const data = join(root, "private");
  const project = join(root, "app");
  mkdirSync(project);
  const npm = join(root, "npm");
  writeFileSync(
    npm,
    `#!/bin/sh
set -eu
test "$*" = 'ci --ignore-scripts --omit=dev --no-bin-links --no-audit --no-fund'
p=node_modules/better-sqlite3/prebuilds
mkdir -p "$p"
cp "${process.cwd()}/$p/linux-${process.arch}.node" "$p/"
[ -f "${root}/finish" ]
`,
  );
  chmodSync(npm, 0o700);
  const call = (...args: string[]) =>
    spawnSync(process.execPath, ["scripts/node-runtime.mjs", data, project, ...args], {
      encoding: "utf8",
      timeout: 20000,
      env: { PATH: `${root}:/usr/bin`, HOME: root },
    });
  const pending = call("--check").stdout;
  const hash = pending.trim().split(" ")[1] ?? "";
  expect(call("--install", hash).status).toBe(1);
  expect(call("--check").stdout).toEqual(pending);
  expect(readdirSync(data)).toEqual([]);
  writeFileSync(join(root, "finish"), "");
  expect(call("--install", hash).status).toBe(1);
  expect(call("--check").stdout).toBe(pending);
  const lock: { packages: Record<string, { optional?: boolean; dev?: boolean; devOptional?: boolean }> } =
    JSON.parse(readFileSync("package-lock.json", "utf8"));
  for (const [path, { dev, devOptional, optional }] of Object.entries(lock.packages)) {
    if (!path || dev || devOptional || optional) continue;
    cpSync(path, join(root, path), { recursive: true, filter: (p) => !p.endsWith("/node_modules/.bin") });
  }
  for (const binary of [
    `@koromix/koffi-linux-${process.arch}`,
    `@ast-grep/napi-linux-${process.arch}-gnu`,
    `@oxc-resolver/binding-linux-${process.arch}-gnu`,
  ]) {
    const path = join("node_modules", binary);
    cpSync(path, join(root, path), { recursive: true });
  }
  writeFileSync(npm, '#!/bin/sh\ncp -r "$(dirname "$0")/node_modules" .\n');
  const launch = (...args: string[]) =>
    spawnSync(process.execPath, ["src/surface/launch.ts", data, project, ...args], {
      encoding: "utf8",
      timeout: 20000,
      env: { PATH: `${root}:/usr/bin`, HOME: root },
    });
  const workspace = join(project, ".dokimos");
  mkdirSync(workspace, { mode: 0o700 });
  writeFileSync(join(workspace, "state.db"), "synthetic", { mode: 0o600 });
  const ready = launch("--install", hash);
  expect(existsSync(join(workspace, "ledger.db"))).toBe(false);
  expect(ready.stdout).toMatch(/^READY /);
  expect(call("--check").stdout).toBe(ready.stdout);
  writeFileSync(npm, "#!/bin/sh\nexit 1\n");
  expect(launch("--check").stdout).toBe(ready.stdout);
  const installed = join(data, ready.stdout.trim().slice(6), "src/version.ts");
  expect(readFileSync(installed, "utf8")).toContain("VERSION");
  const identify = (cwd: string) =>
    execFileSync(
      process.execPath,
      [
        "--input-type=module",
        "-e",
        'import {buildHash} from "./src/core/build.ts"; process.stdout.write(buildHash())',
      ],
      { cwd, encoding: "utf8" },
    );
  expect(identify(join(data, ready.stdout.trim().slice(6)))).toBe(identify(process.cwd()));
  const published = join(data, ready.stdout.trim().slice(6));
  const winner = join(root, "winner");
  const race = () => {
    renameSync(published, winner);
    writeFileSync(
      npm,
      `#!/bin/sh
cp -r "$(dirname "$0")/node_modules" .
mv "${winner}" "${published}"
`,
    );
    return call("--install", hash);
  };
  expect(race().stdout).toBe(ready.stdout);
  expect(readdirSync(data)).toEqual([ready.stdout.trim().slice(6)]);
  writeFileSync(installed, "modified");
  expect(race().status).toBe(1);
  expect(readFileSync(installed, "utf8")).toBe("modified");
  expect(call("--check").status).toBe(1);
  expect(launch("--check").stderr).toMatch(/^The installed Dokimos packages/);
}, 60000);

test("setup rejects data aliases and locations that would let the project modify installed code", ({
  onTestFinished,
}) => {
  const root = mkdtempSync(join(tmpdir(), "dokimos-locations-"));
  onTestFinished(() => rmSync(root, { recursive: true }));
  const app = join(root, "app");
  const data = join(root, "data");
  mkdirSync(app);
  mkdirSync(data);
  const alias = join(root, "link");
  symlinkSync(data, alias);
  for (const dir of [app, join(app, "runtime"), alias, join(alias, "runtime"), `${root}/missing/../data`]) {
    expect(() => setup([dir, app, "--check"])).toThrow();
  }
});
