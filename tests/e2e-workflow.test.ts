import { spawnSync } from "node:child_process";
import { hash } from "node:crypto";
import { mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { profileId } from "../src/browser/hosts/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage } from "../src/core/files.ts";
import { Server } from "../src/surface/mcp.ts";
import { VERSION } from "../src/version.ts";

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
const steps = (text: string) => [...text.matchAll(/^(?:## )?(\d+)\. /gm)].map((m) => m[1]);
const section = (text: string, name: string) => text.split(`## ${name}\n`)[1]?.split("\n## ")[0] ?? "";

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
    expect(text.trimEnd().split("\n").length).toBeLessThan(60);
    const header = text.split("---\n")[1] ?? "";
    expect(header).toContain("disable-model-invocation: true");
    expect(header).not.toContain("\nallowed-tools:");
  }
  for (const name of ["run", "bug-hunt"]) expect(steps(body(`${name}/SKILL`))).toEqual([..."123456"]);
});

const required: Record<string, string[]> = {
  "generate-regression/SKILL": ["run/ledger", "run/plan-format"],
  "generate-smoke/SKILL": ["run/ledger", "run/plan-format"],
  "run/plan-format": ["run/authoring", "run/preview"],
  "run/report": [
    "run/start-check",
    "run/target-checks",
    "run/optional-evidence",
    "run/transition",
    "run/manual-start",
    "run/held",
    "run/protected",
    "run/authority",
    "run/deployment",
    "run/intermittent",
    "test/recording",
    "run/reviews",
    "run/session",
    "run/entries",
    "run/recovery",
  ],
  "run/SKILL": ["run/saved-plan", "run/report"],
  "login/SKILL": ["setup/sign-in"],
  "bug-hunt/SKILL": ["run/report"],
  "test/SKILL": ["generate-regression/SKILL", "run/SKILL", "run/ledger"],
  "test/verification": ["test/exports", "test/recording", "test/attachments", "test/number"],
};
test("guide links resolve and the safety, planning and verification guides stay reachable", () => {
  const linked = new Set<string>();
  for (const [name, text] of Object.entries(guides)) {
    expect(text.trim(), name).not.toBe("");
    for (const [, target] of text.matchAll(/skills\/([\w/-]+\.md)/g)) {
      expect(guides, name).toHaveProperty([target ?? ""]);
      linked.add(target ?? "");
    }
  }
  expect(Object.keys(guides).filter((name) => !name.endsWith("/SKILL.md") && !linked.has(name))).toEqual([]);
  expect(steps(body("run/report").split("## Browser safety and evidence")[1] ?? "")).toEqual(["4", "5"]);
  expect(body("run/authoring")).toContain("## Generator research\n");
  for (const [guide, targets] of Object.entries(required))
    for (const target of targets) expect(body(guide), guide).toContain(`skills/${target}.md`);
});

function missing(path: string, all: Record<string, string>) {
  const text = all[path] ?? "";
  const broken = [];
  for (const sentence of text.replace(/\s+/g, " ").split(/(?<=[.?!]) /)) {
    for (const ref of sentence.matchAll(/\bsteps? (\d+(?:(?:, | and | or | to |[-–])\d+)*)/gi)) {
      const rest = sentence.slice(ref.index + ref[0].length);
      const named =
        /^ (?:of|in) (?:\*\*([^*]+)\*\* in )?(?:`\$\{CLAUDE_PLUGIN_ROOT\}\/skills\/([\w/-]+\.md)`|\/dokimos:([\w-]+))/.exec(
          rest,
        );
      let guide = text;
      if (named) {
        guide = all[named[2] ?? `${named[3]}/SKILL.md`] ?? "";
        if (named[1]) guide = section(guide, named[1]);
      } else if (
        rest.startsWith(" of ") ||
        /\.md\b|\bguide\b|\/dokimos:/.test(sentence.replaceAll(`/dokimos:${path.split("/")[0]}`, ""))
      )
        guide = "";
      const available = steps(guide);
      if (ref[1]?.match(/\d+/g)?.some((n) => !available.includes(n))) broken.push(sentence);
    }
  }
  return broken;
}
test("numbered instructions resolve to their owner and section, including references across guides", () => {
  for (const name of skills) expect(missing(`${name}/SKILL.md`, guides), name).toEqual([]);
  const guide = `\x60${plugin}/skills/demo/target.md\x60`;
  const broken = missing("demo/SKILL.md", {
    "demo/SKILL.md": `1. Start. Return to step 1. Use steps 1, 2 and 3. Use step 4 of **Safety** in ${guide}. See ${guide} and use step 1. Do step 1 in /dokimos:gone.`,
    "demo/target.md": "## Safety\n4. Check.\n## Other\n8. End.",
  });
  expect(broken).toEqual([
    "Use steps 1, 2 and 3.",
    `See ${guide} and use step 1.`,
    "Do step 1 in /dokimos:gone.",
  ]);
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

  const tracing = body("debrief/tracing");
  for (const phrase of [
    "Unknown",
    "multiple contributing",
    "Make no change",
    "Keep local",
    "Relax restriction",
    "Fix Dokimos defect",
    "Propose reusable capability",
    "unfamiliar application",
  ]) {
    expect(tracing, phrase).toContain(phrase);
  }
  expect(skill).toContain("Make no change");
  expect(skill).toContain("unfamiliar application");
  expect(tracing).toMatch(/incomplete incident/i);
  expect(tracing).toMatch(/single serious defect/i);
});

test("plans keep glossary names, all coverage fields and the shared discovery limits", () => {
  const terms = [...read("GLOSSARY.md").matchAll(/\*\*([^*]+)\*\*/g)]
    .map((hit) => hit[1] ?? "")
    .filter((name) => name.includes(" ") && name !== "Unconfirmed Case");
  expect(terms).toEqual(
    expect.arrayContaining(["Existing Tests", "Live Effect", "Outside-Browser Check", "Risk Priority"]),
  );
  for (const term of terms) {
    const pattern = new RegExp(`\\b${term.replace(/[^\w -]/g, "\\RegExp.escape(term)")}s?\\b`, "ig");
    for (const [file, text] of Object.entries(guides))
      for (const hit of text.matchAll(pattern)) expect(hit[0].startsWith(term), file).toBe(true);
  }
  expect(
    body("run/authoring")
      .match(/^\| ID \|.*$/m)?.[0]
      ?.split("|")
      .slice(1, -1)
      .map((c) => c.trim()),
  ).toEqual([
    "ID",
    "Intent",
    "Priority",
    "Category",
    "Source",
    "Prerequisites",
    "Steps & Data",
    "Expected",
    "Proof",
    "Status",
  ]);
  const budget = section(body("test/verification"), "Shared discovery budget");
  for (const key of ["discovery_lookups", "discovery_excerpts", "discovery_excerpt_lines"])
    expect(budget).toContain(`\x60${key}\x60`);
  expect(budget).toContain(`${launcher} context --no-sync --details "/orders"`);
  for (const field of ["plan_id", "generation=", "--paste", "MCP only"]) expect(budget).toContain(field);
  expect(budget).toContain(`${launcher} plans check "<plan>" --no-sync`);
  expect(body("test/SKILL")).toContain(
    `${launcher} context --no-sync "<ticket>" --seed "<plan>" --goal=auto`,
  );
  const cases = body("run/ledger").split("- **cases**")[1]?.split("- **dispositions**")[0] ?? "";
  for (const field of ['"shared":["setting-id"]', '"fix_components":["web"]']) expect(cases).toContain(field);
});

test.each(["smoke", "regression"])("%s opens with the plan ID format and ledger link", (mode) => {
  const first = body(`generate-${mode}/SKILL`).split(/^1\. /m)[1]?.split(/^2\. /m)[0] ?? "";
  expect(first).toContain(`<ticket-or-slug>-${mode}-<unique>`);
  expect(first).toContain(`${plugin}/skills/run/ledger.md`);
});

test("plan recovery documents identity fields, inventory and the save command", () => {
  const plan = section(body("run/ledger"), "Plan");
  expect(body("run/authoring")).toContain('plan_id="<plan>"');
  for (const field of ["pasted", "created_ms", "generation=", "generation", "obligation_ids"])
    expect(plan).toContain(`\x60${field}\x60`);
  expect(plan).toContain(`${launcher} plans "<plan>" --inspect`);
  expect(plan).toContain(`${launcher} plans seed "<target>" --no-sync --name "<plan>"`);
  expect(plan).toContain(`${launcher} plans ".dokimos/plans/<plan>.md" --inventory`);
  expect(plan).toContain(`${launcher} plans save "<plan>" --record '<JSON>'`);
});

test("confirmation includes a complete rule answer and the case correction command", () => {
  const guide = section(body("run/ledger"), "Confirm");
  expect(guide).toContain("`plans save`");
  const record = guide.split(`${launcher} plans confirm "<plan>" --record '`)[1]?.split("'")[0];
  expect(JSON.parse(record ?? "")).toEqual([
    { id: "C2", expected: expect.any(String), source: expect.any(String) },
  ]);
});

test("standalone starts show all modes and batch selection flags", () => {
  const start = section(body("run/ledger"), "Start");
  expect(start).toContain(`${launcher} plans start "<plan>" --run "<RUN>" --mode=regression`);
  for (const flag of [
    "--mode=smoke",
    "--mode=comprehensive",
    "--batch-size 0",
    "--next-batch",
    "--next-batch --prior-runs RUN1 RUN2",
    "--cases C1 C3",
  ])
    expect(start).toContain(`\x60${flag}\x60`);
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

test("setup describes the supported verification modes and the same CLI responds outside the checkout", () => {
  const cwd = workspace();
  const guide = body("setup/sign-in");
  const normal = section(guide, "Default mode");
  for (const item of [
    "MISSING",
    "UNCHECKED",
    "`auth login --no-verify`",
    "`browser_reset`",
    "**Visible verification**",
  ])
    expect(normal).toContain(item);
  expect(normal.match(/`reload_auth=true`/g)).toHaveLength(1);
  expect(normal).not.toContain("auth status --live");
  for (const name of ["Shared Browser", "After expiry"]) {
    const path = section(guide, name);
    expect(path.match(/`auth status --live`/g)).toHaveLength(1);
    const states = ["VALID", "EXPIRED", "INCONCLUSIVE", "BLOCKED"];
    for (const item of [...states, "`reload_auth=true`", "**Visible verification**"])
      expect(path, name).toContain(item);
  }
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

test("login hands off to one saved visit and visible checks even when the probe succeeds", () => {
  const login = body("login/SKILL");
  const guide = body("setup/sign-in");
  expect(login).toContain(`${plugin}/skills/setup/sign-in.md`);
  expect(login).not.toContain("auth status --live");
  expect(guide).toContain("**Reconnect**");
  expect(guide).toContain("skills/setup/recovery.md");
  const reconnect = section(body("setup/recovery"), "Reconnect");
  expect(reconnect).toContain("skills/setup/sign-in.md");
  expect(reconnect).toContain("**Before closing tabs**");
  expect(reconnect).toContain("**Visible verification**");
  for (const name of ["Before closing tabs", "Visible verification"]) expect(login).toContain(`**${name}**`);
  const before = section(guide, "Before closing tabs");
  expect(before).toContain("`auth status`");
  expect(before).not.toContain("auth status --live");
  const visible = section(guide, "Visible verification");
  expect(guide.match(/`goto`/g)).toHaveLength(1);
  for (const item of [
    "`browser_act`",
    "`goto`",
    "`base_url`",
    "`snapshot=true`",
    "`auth_expired`",
    "**After expiry**",
    "`evidence.http`",
    "`errors_observed`",
    "**Account**",
    "**Agency**",
    "`target_agency`",
    "`[standing_approval].agency`",
    "BLOCKED",
  ])
    expect(visible).toContain(item);
});

test.each(["MISSING", "UNCHECKED"])("login carries offline %s into the Saved Profile guide", (state) => {
  const guide = body("login/SKILL");
  const commands = guide
    .split(`\x60${launcher} `)
    .slice(1)
    .map((tail) => tail.split("\x60")[0] ?? "");
  expect(commands).toEqual(["doctor", "auth status"]);
  const cwd = workspace();
  mkdirSync(join(cwd, ".dokimos"), { mode: 0o700 });
  const settings = join(cwd, ".dokimos/config.toml");
  writeFileSync(settings, '[app]\nbase_url = "https://app.example.test"\n', { mode: 0o600 });
  if (state === "UNCHECKED") {
    const profile = profileId(loadConfig(settings), cwd);
    mkdirSync(join(personalStorage(true), "profiles", profile), { recursive: true, mode: 0o700 });
  }
  const [doctor, checked] = commands.map((command) =>
    spawnSync(process.execPath, [resolve("src/surface/cli.ts"), ...command.split(" ")], {
      cwd,
      encoding: "utf8",
      timeout: 5000,
    }),
  );
  expect(doctor?.status, doctor?.stderr).toBe(0);
  expect(doctor?.stdout).toContain("browser default");
  expect(checked?.status, checked?.stderr).toBe(1);
  expect(checked?.stdout.trim().split(".")[0]).toBe(state);
  expect(guide).toContain(state);
});

test("the documented preview runs unchanged through the CLI", () => {
  const cwd = workspace();
  const sample = body("run/preview").split("```json\n")[1]?.split("\n```")[0] ?? "";
  const proc = spawnSync(
    process.execPath,
    [resolve("src/surface/cli.ts"), "report", "preview", "--record", sample],
    { cwd, encoding: "utf8", timeout: 5000 },
  );
  expect(proc.status, proc.stderr).toBe(0);
  expect(proc.stdout).toContain("C1 | CHECK BEHAVIOR | unknown | selected");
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
  expect([...seen].sort()).toEqual([
    "auth status",
    "browser release",
    "context",
    "doctor",
    "export spec ID CASE",
    "find",
    "finding add",
    "finding list",
    "finding show",
    "finding verify",
    "impact",
    "map sync",
    "plans",
    "plans check",
    "plans confirm",
    "plans save",
    "plans seed",
    "plans start",
    "report RUN",
    "report preview",
    "ticket",
    "trace",
  ]);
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
