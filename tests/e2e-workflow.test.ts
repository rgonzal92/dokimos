import { spawnSync } from "node:child_process";
import { hash } from "node:crypto";
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage } from "../src/core/files.ts";
import { Server } from "../src/surface/mcp.ts";
import { VERSION } from "../src/version.ts";
import { profileId } from "./browser-profile.ts";

const read = (path: string) => readFileSync(path, "utf8");
const guides = Object.fromEntries(
  readdirSync("skills", { recursive: true, encoding: "utf8" })
    .filter((file) => file.endsWith(".md"))
    .map((file) => [file, read(join("skills", file))]),
);
const skills = Object.keys(guides)
  .filter((name) => name.endsWith("/SKILL.md"))
  .map((name) => name.split("/")[0]);
const body = (name: string) => guides[`${name}.md`] ?? "";
const plugin = `\${CLAUDE_PLUGIN_ROOT}`,
  data = `\${CLAUDE_PLUGIN_DATA}`,
  project = `\${CLAUDE_PROJECT_DIR}`;
const launcher = `"${plugin}/scripts/dokimos" "${data}" "${project}"`;

test("marketplace, runtime, tools and version agree about the installed plugin", () => {
  const manifest = JSON.parse(read(".claude-plugin/plugin.json"));
  const market = JSON.parse(read(".claude-plugin/marketplace.json"));
  expect(manifest).toMatchObject({ name: "dokimos", version: VERSION });
  expect(market).toMatchObject({ name: manifest.name, plugins: [{ name: manifest.name, source: "./" }] });
  expect(market.plugins[0]).not.toHaveProperty("version");
  expect(JSON.parse(read(".mcp.json")).mcpServers.dokimos).toMatchObject({
    command: `${plugin}/scripts/dokimos`,
    args: [data, project, "mcp"],
  });
  expect(JSON.parse(read("hooks/hooks.json")).hooks.PreToolUse[0].hooks[0].command).toContain(
    `node "${plugin}/dist/guard.mjs"`,
  );
  expect(skills.sort()).toEqual(
    "bug-hunt debrief explain findings generate-regression generate-smoke impact login map run setup test".split(
      " ",
    ),
  );
  for (const name of skills) {
    const text = body(`${name}/SKILL`);
    expect(text).toMatch(new RegExp(`^---\nname: ${name}\ndescription: `));
    const header = text.split("---\n")[1] ?? "";
    expect(header).toContain("disable-model-invocation: true");
    expect(header).not.toContain("\nallowed-tools:");
  }
});

test("guide links resolve and no skill guide is orphaned", () => {
  expect(Object.keys(guides).length).toBeLessThanOrEqual(14);
  expect(Object.values(guides).join("").split("\n").length).toBeLessThanOrEqual(1100);
  const linked = new Set<string>();
  for (const [name, text] of Object.entries(guides)) {
    expect(text.trim(), name).not.toBe("");
    for (const [, target] of text.matchAll(/skills\/([\w/-]+\.md)/g)) {
      expect(guides, name).toHaveProperty([target ?? ""]);
      linked.add(target ?? "");
    }
  }
  expect(Object.keys(guides).filter((name) => !name.endsWith("/SKILL.md") && !linked.has(name))).toEqual([]);
});

test.each(["explain", "impact", "map"])("%s reaches no browser run guide", (name) => {
  const pending = new Set([`${name}/SKILL.md`]);
  const visited = new Set<string>();
  for (const guide of pending) {
    visited.add(guide);
    for (const [, target] of (guides[guide] ?? "").matchAll(/skills\/([\w/-]+\.md)/g))
      if (target && !visited.has(target)) pending.add(target);
  }
  expect([...visited].filter((file) => file.startsWith("run/"))).toEqual([]);
});

test("debrief reads only the shipped source and cannot run commands", () => {
  const skill = body("debrief/SKILL");
  const blocked = skill.match(/^disallowed-tools: (.+)$/m)?.[1]?.split(" ");
  expect(blocked).toEqual(
    expect.arrayContaining([
      "Bash",
      "PowerShell",
      "Write",
      "Edit",
      "NotebookEdit",
      "WebFetch",
      "WebSearch",
      "Agent",
      "Skill",
      "mcp__*",
      "Read(~/.local/share/dokimos/**)",
      "Read(./.dokimos/auth/**)",
      "Read(./.dokimos/config.toml)",
      "Read(./.dokimos/map.db*)",
      "Read(./.dokimos/ledger.db*)",
      "Read(./.dokimos/runs/**)",
      "Read(~/.claude/projects/**)",
    ]),
  );
  for (const allowed of ["Read", "Grep", "Glob"]) expect(blocked).not.toContain(allowed);
  for (const word of ["docs/", "GLOSSARY.md", ".claude-plugin/plugin.json"]) expect(skill).toContain(word);
  expect(skill).not.toMatch(/!`|\.dokimos\/runs\/\*\.md/);
  expect(skill).not.toContain(launcher);
  expect(read("README.md")).toContain("/dokimos:debrief");
});

function workspace() {
  const cwd = mkdtempSync(join(tmpdir(), "guides-"));
  onTestFinished(() => rmSync(cwd, { recursive: true, force: true }));
  return cwd;
}
test("guides use the launcher and advertise exactly the available tools", async () => {
  const cwd = workspace();
  const server = new Server(cwd);
  try {
    const response = await server.reply(
      JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/list", params: {} }),
    );
    if (!response?.result) throw Error("Tool discovery failed");
    const { tools } = response.result as { tools: { name: string; description: string }[] };
    const docs = Object.values(guides).join("\n");
    expect(docs).not.toMatch(/\x60dokimos |acli /);
    expect(docs).not.toMatch(/\/(?:dokimos:)?explore\b/i);
    expect([...new Set(docs.match(/\b(?:browser_\w+|map_query)\b/g))].sort()).toEqual(
      tools.map((tool) => tool.name).sort(),
    );
    expect(tools.map((t) => t.description).join(" ")).not.toMatch(/\/(?:dokimos:)?explore\b/i);
    for (const name of [
      "generate-smoke",
      "generate-regression",
      "map",
      "explain",
      "impact",
      "findings",
      "test",
    ]) {
      const guide = body(`${name}/SKILL`);
      expect(guide).not.toMatch(/browser_|mcp__/);
      if (name !== "map") expect(guide).not.toMatch(/map sync|finding add/);
    }
  } finally {
    await server.close();
  }
});

test("setup CLI help commands respond outside the checkout", () => {
  const cwd = workspace();
  for (const args of [
    ["doctor", "--jira", "--help"],
    ["auth", "login", "--help"],
  ]) {
    const proc = spawnSync(process.execPath, [resolve("src/surface/cli.ts"), ...args], {
      cwd,
      encoding: "utf8",
      timeout: 5000,
    });
    expect(proc.status, proc.stderr).toBe(0);
    expect(proc.stdout).toMatch(args[0] === "auth" ? /--no-verify/ : /doctor/);
  }
});

test("the setup guide's own install request gets the Guard's approval prompt", () => {
  const requests = body("setup/SKILL")
    .split("\n")
    .filter((line) => line.startsWith(`${launcher} --request-install`));
  expect(requests).toHaveLength(1);
  const lock = hash("sha256", readFileSync("package-lock.json"));
  const command = requests[0]?.replace("<lock>", lock);
  const input = JSON.stringify({ tool_name: "Bash", tool_input: { command } });
  const { stdout } = spawnSync(process.execPath, ["dist/guard.mjs"], {
    input,
    encoding: "utf8",
    timeout: 5000,
  });
  expect(JSON.parse(stdout).hookSpecificOutput).toMatchObject({
    permissionDecision: "ask",
    updatedInput: { command: `${launcher} --install ${lock}` },
  });
});

test.each(["MISSING", "UNCHECKED"])("auth status reports offline %s for the Saved Profile", (state) => {
  const cwd = workspace();
  mkdirSync(join(cwd, ".dokimos"), { mode: 0o700 });
  const settings = join(cwd, ".dokimos/config.toml");
  writeFileSync(settings, '[app]\nbase_url = "https://app.example.test"\n', { mode: 0o600 });
  if (state === "UNCHECKED") {
    const profile = profileId(loadConfig(settings), cwd);
    mkdirSync(join(personalStorage(true), "profiles", profile), { recursive: true, mode: 0o700 });
  }
  const [doctor, checked] = [["doctor"], ["auth", "status"]].map((args) =>
    spawnSync(process.execPath, [resolve("src/surface/cli.ts"), ...args], {
      cwd,
      encoding: "utf8",
      timeout: 5000,
    }),
  );
  expect(doctor?.status, doctor?.stderr).toBe(0);
  expect(doctor?.stdout).toContain("browser default");
  expect(checked?.status, checked?.stderr).toBe(1);
  expect(checked?.stdout.trim().split(".")[0]).toBe(state);
});

test("all documented launcher examples support help in another application directory", () => {
  const cwd = workspace();
  const seen = new Set<string>();
  for (const guide of Object.values(guides)) {
    for (const tail of guide.split(`\x60${launcher} `).slice(1)) {
      const args = tail.split("\x60")[0]?.match(/"[^"]*"|'[^']*'|\S+/g) ?? [];
      seen.add(args.filter((word) => /^[a-z]+$/i.test(word)).join(" "));
      const params = Array.from(args, (word) => word.replace(/^['"]|['"]$/g, ""));
      params.splice(params.includes("--") ? params.indexOf("--") : params.length, 0, "--help");
      const proc = spawnSync(process.execPath, [resolve("src/surface/cli.ts"), ...params], {
        cwd,
        encoding: "utf8",
        timeout: 5000,
      });
      expect(proc.status, proc.stderr).toBe(0);
      expect(proc.stdout).toContain(args[0] ?? "?");
    }
  }
  expect([...seen]).toEqual(expect.arrayContaining(["context", "plans start", "report RUN"]));
}, 20000);

test("setup refreshes available sources once, reports missing folders in order and reuses unchanged files", () => {
  const cwd = workspace();
  const run = (...args: string[]) => {
    const r = spawnSync(process.execPath, [resolve("src/surface/cli.ts"), ...args], {
      cwd,
      encoding: "utf8",
      timeout: 10000,
    });
    expect(r.status, r.stderr).toBe(0);
    return r.stdout;
  };
  expect(
    spawnSync("git", ["clone", "-q", "--no-checkout", "--shared", process.cwd(), "."], { cwd }).status,
  ).toBe(0);
  run("init");
  for (const dir of ["web", "specs"]) mkdirSync(join(cwd, dir));
  writeFileSync(
    join(cwd, "web/View.tsx"),
    'export function View(){return <div>Hello</div>}\nexport const routes=[{path:"/view",component: View}];',
  );
  writeFileSync(
    join(cwd, ".dokimos/config.toml"),
    `[app]
base_url="https://private.invalid"
[[repos]]
id="web"
root="web"
role="frontend"
[[repos]]
id="api"
root="api"
role="backend"
[[repos]]
id="specs"
root="specs"
role="tests"
`,
    { mode: 0o600 },
  );
  const first = run("map", "sync");
  expect(first).toMatch(
    /Source 1 files=1 nodes=\d+ \(web\)[\s\S]+Gap: Source 2 \(api\) offline[\s\S]+Source 3 files=0 nodes=0 \(specs\)/,
  );
  const generation = first.match(/Generation [0-9a-f]{12,}/)?.[0] ?? "unknown";
  const next = run("map", "sync");
  expect(next).toContain(generation);
  expect(next).toContain("parsed=0 reused=1");
  expect(run("find", "View")).toContain("Source 2 offline");
  mkdirSync(join(cwd, "api"));
  writeFileSync(join(cwd, "api/Order.ts"), "export const order=1;");
  const restored = run("map", "sync");
  expect(restored).not.toContain("offline");
  expect(restored).not.toContain(generation);
  expect(restored).toContain("parsed=1 reused=1");
}, 30000);
