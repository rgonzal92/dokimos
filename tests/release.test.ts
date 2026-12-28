import { execFileSync, spawnSync } from "node:child_process";
import {
  copyFileSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { expect, onTestFinished, test } from "vitest";

const versions = [".claude-plugin/plugin.json", "package.json", "package-lock.json", "src/version.ts"];
function run(root: string, name: string, ...args: string[]) {
  return spawnSync(process.execPath, [resolve("scripts", `${name}.ts`), ...args], {
    cwd: root,
    encoding: "utf8",
    timeout: 10000,
  });
}
function fixture() {
  const root = mkdtempSync(join(tmpdir(), "release-"));
  onTestFinished(() => rmSync(root, { recursive: true }));
  for (const file of versions) {
    const path = join(root, file);
    mkdirSync(dirname(path), { recursive: true });
    copyFileSync(file, path);
  }
  return root;
}
test("version preview preserves all files and patch updates the runtime, plugin and both lock versions", () => {
  const root = fixture(),
    read = () => versions.map((path) => readFileSync(join(root, path), "utf8"));
  const before = read();
  const next = JSON.parse(before[1] ?? "").version.replace(/\d+$/, (part: string) =>
    String(Number(part) + 1),
  );
  const preview = run(root, "bump-version", "patch", "--dry-run");
  expect(preview.status, preview.stderr).toBe(0);
  expect(preview.stdout).toContain(next);
  expect(read()).toEqual(before);
  const result = run(root, "bump-version", "patch");
  expect(result.status, result.stderr).toBe(0);
  const [manifest, pkg, lock, runtime] = read();
  for (const doc of [manifest, pkg, lock]) expect(JSON.parse(doc ?? "").version).toBe(next);
  expect(JSON.parse(lock ?? "").packages[""].version).toBe(next);
  expect(runtime?.trim()).toBe(`export const VERSION = "${next}";`);
});
test("drifting manifests, lower versions and links fail before changing any version files", () => {
  const root = fixture(),
    runtime = join(root, "src/version.ts");
  const original = readFileSync(runtime, "utf8");
  expect(run(root, "bump-version", "0.0.0").status).toBe(1);
  writeFileSync(runtime, 'export const VERSION = "5.0.0";');
  expect(run(root, "bump-version", "patch").stderr).toMatch(/mismatch/);
  const linked = join(root, ".claude-plugin/plugin.json");
  const copy = join(root, "copy.json");
  copyFileSync(linked, copy);
  rmSync(linked);
  symlinkSync(copy, linked);
  writeFileSync(runtime, original);
  expect(run(root, "bump-version", "patch").stderr).toMatch(/regular/);
  expect(readFileSync(runtime, "utf8")).toBe(original);
});
function repository() {
  const root = fixture(),
    origin = join(root, "local");
  execFileSync("git", ["clone", "-q", "--local", "--shared", "--no-checkout", ".", origin], {
    timeout: 10000,
  });
  const git = (...args: string[]) =>
    execFileSync("git", ["-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", ...args], {
      encoding: "utf8",
      cwd: origin,
      timeout: 10000,
    }).trim();
  function put(file: string, body: string) {
    const path = join(origin, file);
    mkdirSync(dirname(path), { recursive: true });
    writeFileSync(path, body);
  }
  for (const path of versions) put(path, readFileSync(join(root, path), "utf8"));
  for (const path of ["config.example.toml", "scripts/dokimos", ".mcp.json", "hooks/hooks.json"])
    put(path, "fixture");
  for (const path of JSON.parse(readFileSync("src/core/inventory.json", "utf8")))
    if (!versions.includes(path)) put(path, "fixture");
  put("src/core/inventory.json", readFileSync("src/core/inventory.json", "utf8"));
  put("src/core/example.ts", "// helper\nexport const x = 1;\n");
  function record() {
    git("add", "--all");
    git("commit", "--quiet", "-m", "test(release): add synthetic input");
    return git("rev-parse", "HEAD");
  }
  const base = record();
  return { root: origin, base, record, put };
}
test("release comparison checks committed inputs even from a modified checkout", () => {
  const { root, base, record, put } = repository();
  put("README.md", "release notes");
  const doc = record();
  put("skills/test/SKILL.md", "new behavior");
  const feature = record();
  put("src/core/example.ts", "export const transient = 1;\n".repeat(100));
  const check = (...args: string[]) => run(root, "check-release", ...args);
  expect(check(base, doc).stdout).toMatch(/no shipped changes/);
  expect(check(doc, feature).stderr).toMatch(/increase/);
  expect(check("--draft", doc, feature).stdout).toMatch(/\(\+0\)/);
  expect(check(base, base).stderr).toMatch(/distinct/);
  expect(check(feature, base).stderr).toMatch(/ancestor/);
  expect(check("--working-tree").stdout).toMatch(/TypeScript lines 101 /);
}, 20000);

test("draft reviews still enforce exact versions, runtime assets and the 34,000 production line cap", () => {
  const { root, base, record, put } = repository();
  const draft = () => run(root, "check-release", "--draft", base, record());
  put("src/core/boundary.ts", `// Documentation\n\n${"run();\n".repeat(33_998)}`);
  expect(run(root, "check-release", "--working-tree").stdout).toContain("34,000 / 34,000 (0 remaining)");
  put("src/core/boundary.ts", "run();\n".repeat(33_999));
  expect(draft().stderr).toMatch(/line limit/);
  put("src/core/boundary.ts", "// Documentation\n");
  put("src/version.ts", 'export const VERSION = "0.0.1";');
  expect(draft().stderr).toMatch(/mismatch/);
  put("src/version.ts", readFileSync("src/version.ts", "utf8"));
  rmSync(join(root, "dist/tree-sitter-bash.wasm"));
  expect(draft().stderr).toMatch(/Missing Guard/);
}, 20000);

test("settings templates and generated guard changes both require a release", () => {
  const { root, base, record, put } = repository();
  put("config.example.toml", "[browser]");
  const config = record();
  expect(run(root, "check-release", base, config).stderr).toMatch(/increase/);
  put("dist/guard.mjs", "new guard");
  expect(run(root, "check-release", config, record()).stderr).toMatch(/increase/);
  expect(run(root, "bump-version", "patch").status).toBe(0);
  expect(run(root, "check-release", base, record()).stdout).toMatch(/version increased/);
}, 20000);

test("the pre-cutover public template link is accepted only as a base", () => {
  const { root, base, record, put } = repository();
  const path = join(root, "config.example.toml");
  const old = "lib/dokimos/config.example.toml";
  put(old, "[browser]");
  rmSync(path);
  symlinkSync(old, path);
  const linked = record();
  rmSync(path);
  put("config.example.toml", "[browser]");
  const after = record();
  expect(run(root, "check-release", "--draft", base, linked).stderr).toMatch(/regular/);
  const comparison = run(root, "check-release", "--draft", linked, after);
  expect(comparison.status, comparison.stderr).toBe(0);
  rmSync(path);
  symlinkSync("other", path);
  const bad = record();
  rmSync(path);
  put("config.example.toml", "[browser]");
  expect(run(root, "check-release", "--draft", bad, record()).stderr).toMatch(/regular/);
}, 15000);
