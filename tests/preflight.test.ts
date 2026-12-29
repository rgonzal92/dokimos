import { spawnSync } from "node:child_process";
import {
  chmodSync,
  cpSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  readlinkSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { hostname, tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { beforeEach, expect, test } from "vitest";
import { profileId } from "../src/browser/hosts/index.ts";
import { shippedFiles } from "../src/core/build.ts";
import { loadConfig } from "../src/core/config.ts";

let home: string;
let cwd: string;
const args = ["setup", "preflight", "--json"];
beforeEach(() => {
  home = mkdtempSync(join(tmpdir(), "preflight-"));
  cwd = join(home, "app");
  mkdirSync(cwd);
  symlinkSync("/usr/bin/git", join(home, "git"));
  return () => rmSync(home, { recursive: true, force: true });
});
function command(...argv: string[]) {
  return spawnSync(process.execPath, argv, {
    cwd,
    encoding: "utf8",
    env: { HOME: home, PATH: argv.includes("--jira") ? home : process.env.PATH },
  });
}
test("an uninstalled runtime reports only the required approval and leaves all storage alone", () => {
  const data = join(home, "data");
  const plugin = join(home, "plugin");
  for (const path of shippedFiles(process.cwd())) cpSync(path, join(plugin, path));
  const result = command(join(plugin, "src/surface/launch.ts"), data, cwd, ...args);
  expect(result.status, result.stderr).toBe(0);
  expect(JSON.parse(result.stdout)).toEqual({
    status: "approval_required",
    lock: expect.stringMatching(/^[a-f0-9]{64}$/),
  });
  expect(existsSync(data)).toBe(false);
  expect(existsSync(join(cwd, ".dokimos"))).toBe(false);
});
const launch = resolve("src/surface/launch.ts");
const lock = "0".repeat(64);
test.each<[string, RegExp, () => string[]]>([
  [
    "shared storage",
    /belongs to you/,
    () => {
      mkdirSync(join(home, "data"));
      chmodSync(join(home, "data"), 0o777);
      return args;
    },
  ],
  ["another command before installation", /not installed/, () => ["doctor"]],
  ["a missing npm", /^npm did not run/, () => [...args, "--jira"]],
  ["a changed lock", /lock does not match/, () => ["--install", lock]],
  ["a missing lock", /lock does not match/, () => ["--install"]],
  ["extra arguments", /--help/, () => ["--check", "extra"]],
])("setup names the failed check for %s without private paths", (_name, hint, prepare) => {
  const data = join(home, "data");
  const { status, stdout, stderr } = command(launch, data, cwd, ...prepare());
  expect(status).toBe(1);
  const shown: string = stdout ? JSON.parse(stdout).hint : stderr.trim();
  expect(shown).toMatch(hint);
  expect(shown).not.toContain(home);
});
test.each([
  ["a data folder with no parent", "missing/data", "app"],
  ["a data folder inside the project", "app/data", "app"],
  ["a missing project", "data", "gone"],
  ["a project that is a file", "data", "app/file"],
])("setup explains %s", (_name, data, project) => {
  writeFileSync(join(cwd, "file"), "");
  const result = command(launch, join(home, data), join(home, project), ...args);
  expect(result.status).toBe(1);
  expect(JSON.parse(result.stdout)).toEqual({
    status: "blocked",
    hint: expect.stringMatching(/^Dokimos cannot use this project or plugin data path/),
  });
  expect(existsSync(join(home, data))).toBe(false);
});
test("setup asks for a newer Node.js before checking anything else", () => {
  const old = `data:text/javascript,Object.defineProperty(process,"versions",{value:{...process.versions,node:"22.9.0"}})`;
  const result = command("--import", old, launch, join(home, "data"), cwd, ...args);
  expect(JSON.parse(result.stdout).hint).toMatch(/^Dokimos needs Node\.js 24/);
});
test.each([
  ["a failed package download", "exit 1", /^npm could not install/],
  ["packages that npm settings left out", "exit 0", /^npm finished, but the installed packages/],
])("setup explains %s without repeating what npm printed", (_name, ending, hint) => {
  const data = join(home, "data");
  const digest = JSON.parse(command(launch, data, cwd, ...args).stdout).lock;
  const script = `#!/bin/sh\necho synthetic-token\necho synthetic-token >&2\n${ending}\n`;
  writeFileSync(join(home, "npm"), script, { mode: 0o700 });
  const result = spawnSync(process.execPath, [launch, data, cwd, "--install", digest], {
    encoding: "utf8",
    env: { HOME: home, PATH: home },
  });
  expect(result.status).toBe(1);
  expect(result.stderr).toMatch(hint);
  expect(result.stdout + result.stderr).not.toContain("synthetic-token");
  expect(readdirSync(data)).toEqual([]);
});
test("setup explains a data folder it cannot create", () => {
  const parent = join(home, "locked");
  mkdirSync(parent, { mode: 0o500 });
  const digest = JSON.parse(command(launch, join(parent, "data"), cwd, ...args).stdout).lock;
  const result = command(launch, join(parent, "data"), cwd, "--install", digest);
  expect(result.stderr).toMatch(/^The plugin data folder/);
});
test.each([
  ["no arguments", []],
  ["--help", ["--help"]],
  ["-h", ["-h"]],
  ["a command's --help", ["find", "--help"]],
])("usage is available before installation for %s", (_name, argv) => {
  const data = join(home, "data");
  const result = command(launch, data, cwd, ...argv);
  expect(result.status, result.stderr).toBe(0);
  expect(result.stdout).toContain("setup preflight --json");
  expect(result.stdout).toContain("--request-install LOCK");
  expect(existsSync(data)).toBe(false);
});
function repo() {
  expect(
    spawnSync("git", ["clone", "-q", "--no-checkout", "--shared", process.cwd(), "."], { cwd }).status,
  ).toBe(0);
}
function preflight(...flags: string[]) {
  const result = command(resolve("src/surface/cli.ts"), ...args, ...flags);
  expect(result.status, result.stderr).toBe(0);
  return JSON.parse(result.stdout);
}
test("template setup reports local options without assigning an app or checking its profile", () => {
  repo();
  mkdirSync(join(cwd, "tsconfig.json"));
  writeFileSync(join(cwd, "project.csproj"), "");
  expect(preflight()).toMatchObject({
    status: "ready",
    build: expect.stringMatching(/^[a-f0-9]{64}$/),
    sealedRuns: [],
    settings: "template",
    profile: "skipped",
    markers: { tsconfig: false, csproj: true },
    integrations: { acli: expect.any(Boolean), glab: expect.any(Boolean), bwrap: expect.any(Boolean) },
    browsers: {
      display: false,
      sharedAvailable: false,
      chrome: expect.any(Boolean),
      msedge: expect.any(Boolean),
    },
  });
  expect(existsSync(join(cwd, ".dokimos/config.toml"))).toBe(true);
  expect(existsSync(join(home, ".local"))).toBe(false);
});
function settings(value: string) {
  const dir = join(cwd, ".dokimos");
  mkdirSync(dir, { recursive: true, mode: 0o700 });
  writeFileSync(join(dir, "config.toml"), value, { mode: 0o600 });
}
test("invalid settings give bounded section hints without echoing secrets or checking a profile", () => {
  repo();
  settings(
    'target_agency="private email@example.test"\n[app]\nbase_url="https://app.test"\n[browser]\nchannel="secret-channel"',
  );
  const report = preflight("--jira");
  expect(report).toMatchObject({
    settings: "invalid",
    profile: "skipped",
    hints: [expect.stringContaining("target_agency"), expect.stringContaining("browser")],
  });
  expect(JSON.stringify(report)).not.toMatch(/secret-channel|email@/);
  expect(report).not.toHaveProperty("jira");
});
const app = 'target_agency="North Depot"\n[app]\nbase_url="https://app.test"\n[browser]\n';
test("offline diagnostics report a missing profile and zero sources without creating personal storage", () => {
  repo();
  settings(`${app}executable_path = "./unavailable"`);
  const result = preflight();
  expect(result).toMatchObject({
    settings: "configured",
    sources: 0,
    profile: "missing",
    mode: "default",
    target_agency: "North Depot",
    browsers: { configured: false },
  });
  expect(result).not.toHaveProperty("jira");
  expect(command(resolve("src/surface/cli.ts"), "auth", "status").stdout).toMatch(/^MISSING/);
  expect(existsSync(join(home, ".local"))).toBe(false);
});
function savedProfile() {
  repo();
  settings(app);
  const profile = profileId(loadConfig(join(cwd, ".dokimos/config.toml")), cwd);
  const path = join(home, ".local/share/dokimos/profiles", profile);
  mkdirSync(path, { recursive: true, mode: 0o700 });
  return path;
}
test("editing a profile key switches offline checks without launching a browser", () => {
  savedProfile();
  expect(preflight().profile).toBe("unchecked");
  for (const changed of [
    app.replace("app.test", "other.test"),
    `${app}channel="msedge"`,
    `${app}executable_path="./absent"`,
  ]) {
    settings(changed);
    expect(preflight().profile).toBe("missing");
  }
  settings(`${app}shared=true\nheadless=false`);
  expect(preflight()).toMatchObject({ mode: "shared", profile: "missing", sharedOwner: "none" });
});
test("setup reports a blocked workspace and a Git remedy before private writes", () => {
  const result = command(resolve("src/surface/cli.ts"), ...args);
  expect(result.status).toBe(1);
  expect(JSON.parse(result.stdout)).toMatchObject({
    status: "blocked",
    hint: expect.stringContaining("git init"),
  });
  expect(existsSync(join(cwd, ".dokimos"))).toBe(false);
});
test("optional Jira diagnostics only run on request for configured settings", () => {
  repo();
  settings(app);
  expect(preflight()).not.toHaveProperty("jira");
  expect(preflight("--jira").jira).toContain("Missing acli");
});
test.each([
  [`${hostname()}-${process.pid}`, "locked"],
  [`${hostname()}-99999999`, "stale"],
  [`other-${hostname()}-1`, "foreign"],
  ["../unknown-1", "uncertain"],
])("offline status retains the lock %s and reports %s", (target, status) => {
  const marker = join(savedProfile(), "SingletonLock");
  symlinkSync(target, marker);
  expect(preflight().profile).toBe(status);
  expect(readlinkSync(marker)).toBe(target);
});
