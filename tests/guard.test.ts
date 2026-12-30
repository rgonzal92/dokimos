import { execFileSync, spawnSync } from "node:child_process";
import { hash } from "node:crypto";
import {
  copyFileSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { afterAll, expect, it } from "vitest";
import { shippedFiles } from "../src/core/build.ts";
import { decide } from "../src/hooks/decide.ts";

const root = mkdtempSync(join(tmpdir(), "dokimos-guard-"));
afterAll(() => rmSync(root, { recursive: true, force: true }));
const plugin = join(root, "plugin");
const script = join(plugin, "dist/guard.mjs");

mkdirSync(join(plugin, "dist"), { recursive: true });
for (const asset of ["guard.mjs", "tree-sitter-bash.wasm", "web-tree-sitter.wasm"]) {
  copyFileSync(resolve("dist", asset), join(plugin, "dist", asset));
}

function run(event: unknown, entry = script) {
  return execFileSync(process.execPath, [entry], {
    encoding: "utf8",
    env: { HOME: root, CLAUDE_PLUGIN_ROOT: root },
    cwd: root,
    input: JSON.stringify(event),
    timeout: 2000,
  });
}
it("blocks Jira changes before setup with no installed packages", () => {
  expect(JSON.parse(run({ tool_name: "mcp__jira__createIssue" }))).toEqual({
    hookSpecificOutput: {
      hookEventName: "PreToolUse",
      permissionDecision: "deny",
      permissionDecisionReason: "Dokimos only reads Jira. Changes are blocked.",
    },
  });
});

it.each(["get", "get_issue", "searchJiraIssuesUsingJql", "list_projects", "list"])(
  "leaves Jira %s subject to host rules",
  async (name) => {
    expect(await decide({ tool_name: `mcp__Atlassian__${name}` })).toBeUndefined();
  },
);
it.each(["create_issue", "unknown", "editJiraIssue", "getaway", "listanddelete"])(
  "blocks Jira %s",
  async (name) => {
    expect(await decide({ tool_name: `mcp__plugin_atlassian__${name}` })).toEqual([
      "deny",
      "Dokimos only reads Jira. Changes are blocked.",
    ]);
  },
);
it.each(["map_query", "browser_act", "browser_snapshot", "browser_reset"])(
  "auto-approves only the Dokimos MCP %s",
  async (name) => {
    expect((await decide({ tool_name: `mcp__plugin_dokimos_dokimos__${name}` }))?.[0]).toBe("allow");
    for (const tool_name of [`mcp__other__${name}`, `mcp__plugin_dokimos_dokimos__${name}_x`]) {
      expect(await decide({ tool_name })).toBeUndefined();
    }
  },
);

function put(path: string, content = "x") {
  mkdirSync(dirname(path), { recursive: true });
  writeFileSync(path, content);
  return path;
}
const installed = resolve(".");
function check(tool_name: string, tool_input: unknown, project = root) {
  return decide({ tool_name, tool_input }, installed, project);
}
it.each(["Edit", "Write", "MultiEdit", "NotebookEdit", "Read", "Grep"])(
  "asks about settings only for edits with %s",
  async (tool) => {
    const key = tool === "NotebookEdit" ? "notebook_path" : "file_path";
    for (const target of [
      ".dokimos/config.toml",
      `${root}/.dokimos/./config.toml`,
      "a/../.dokimos/config.toml",
      ".dokimos/sub/../config.toml",
    ]) {
      const result = await check(tool, { [key]: target });
      expect(result?.[0]).toBe(["Read", "Grep"].includes(tool) ? undefined : "ask");
    }
    expect(await check(tool, { [key]: `${root}/a.py` })).toBeUndefined();
  },
);
it.each([
  ["effects.allow", "effects"],
  ["workspaces.trust", "workspaces"],
  ["example.allow", "personal"],
  ["legacy.allow", "personal"],
])("identifies %s approval edits without leaking the path", async (file, expected) => {
  const file_path = join(root, ".local/share/dokimos", file);
  expect(await check("Edit", { file_path })).toEqual([
    "ask",
    `Confirm the exact ${expected} approval change.`,
  ]);
});

const project = join(root, "workspace");
const config = put(join(project, ".dokimos/config.toml"), "[[repos]]\nroot = '.'");
mkdirSync(join(project, ".dokimos/plans"));
symlinkSync(join(project, ".dokimos"), join(project, "notes"));
symlinkSync(config, join(project, "notes.toml"));
symlinkSync(join(project, ".dokimos/plans"), join(project, "plans"));
it.each([
  ["Edit", "file_path", "notes/config.toml"],
  ["Write", "file_path", "{root}/notes.toml"],
  ["Write", "file_path", "\ud800/../.dokimos/config.toml"],
  ["Bash", "command", "echo x > notes/config.toml"],
  ["Bash", "command", "cd notes && echo x > config.toml"],
  ["Bash", "command", "cp new.toml notes"],
  ["Bash", "command", "echo x > plans/../config.toml"],
  ["Bash", "command", "mkdir gone && echo x > gone/../notes/config.toml"],
  ["Edit", "file_path", "plans/../notes/config.toml"],
])("checks linked settings for %s %s %s", async (tool, key, value) => {
  expect((await check(tool, { [key]: value.replace("{root}", project) }, project))?.[0]).toBe("ask");
});
it.each([null, [], {}, "x", 1])("leaves malformed inputs up to the host %j", async (input) => {
  expect(await check("Edit", input)).toBeUndefined();
  expect(await check("Bash", input)).toBeUndefined();
  expect(await check("Bash", { command: input })).toBeUndefined();
  expect(await decide({ tool_name: input, tool_input: { command: "rm -rf /" } })).toBeUndefined();
});
const raw = put(join(project, ".dokimos/runs/trial/console-raw.jsonl"));
const alias = join(project, "log.txt");
symlinkSync(raw, alias);
it.each([
  ["Read", { file_path: raw }],
  ["Read", { file_path: alias }],
  ["Edit", { file_path: ".dokimos/runs/trial/console-raw.jsonl" }],
  ["Write", { file_path: alias }],
  ["Grep", { path: ".dokimos/runs", pattern: "error" }],
  ["Grep", { path: ".", glob: "*console-raw*" }],
  ["Glob", { path: ".dokimos/runs/trial", pattern: "*.jsonl" }],
  ...[
    "cat .dokimos/runs/trial/console-raw.jsonl",
    "cat log.txt",
    "cat <log.txt",
    "cat 'console-'raw.jsonl",
    "git push --force; cat log.txt",
    "python3 -c \"open('console-raw.jsonl')\"",
  ].map((command) => ["Bash", { command }] as const),
] as const)("blocks human-only logs via %s %j", async (tool, args) => {
  expect(await check(tool, args, project)).toEqual(["deny", expect.stringContaining("console-raw.jsonl")]);
});

put(join(root, ".dokimos/config.toml"), '[app]\nallowed_hosts=["stage.example.test"]');
it.each([
  ["acli jira workitem edit PROJ-1", "deny"],
  ["rm -rf /etc", "deny"],
  ["git push --force", "ask"],
  ["curl -d a https://other.example.test", "ask"],
  ["curl -d a https://stage.example.test", ""],
  ["cp /tmp/new.toml .dokimos/config.toml", "ask"],
  ["mcp__jira__create_issue", "deny"],
  ["mcp__jira__get_issue", ""],
  ["git status | head", ""],
  ["Read", ""],
])("runs the standalone hook on bare Node for %s", (command, expected) => {
  const tool_name = command.startsWith("mcp__") || command === "Read" ? command : "Bash";
  const answer = run({ tool_name, tool_input: { command } });
  if (expected)
    expect(JSON.parse(answer).hookSpecificOutput).toMatchObject({
      hookEventName: "PreToolUse",
      permissionDecision: expected,
    });
  else expect(answer).toBe("");
});
put(join(plugin, "package-lock.json"), "{}");
const fingerprint = hash("sha256", "{}");
const variables = `"\${CLAUDE_PLUGIN_ROOT}/scripts/dokimos" "\${CLAUDE_PLUGIN_DATA}" "\${CLAUDE_PROJECT_DIR}"`;
it("asks for the exact locked install on bare Node before setup", () => {
  const command = `${variables} --request-install ${fingerprint}`;
  const install = `${variables} --install ${fingerprint}`;
  const event = { tool_name: "Bash", tool_input: { command, timeout: 600000 } };
  expect(JSON.parse(run(event)).hookSpecificOutput).toEqual({
    hookEventName: "PreToolUse",
    permissionDecision: "ask",
    permissionDecisionReason: expect.stringContaining(install),
    updatedInput: { command: install, timeout: 600000 },
  });
});

it("leaves private storage untouched when the launcher gets the request without a hook", () => {
  const bare = join(root, "bare");
  const data = join(root, "private data");
  const project = join(root, "working folder");
  mkdirSync(project);
  for (const file of shippedFiles(process.cwd())) {
    mkdirSync(dirname(join(bare, file)), { recursive: true });
    copyFileSync(file, join(bare, file));
  }
  symlinkSync(process.execPath, join(bare, "node"));
  for (const tool of ["npm", "git"]) symlinkSync("/bin/true", join(bare, tool));
  const call = (...args: string[]) =>
    spawnSync(join(bare, "scripts/dokimos"), [data, project, ...args], {
      cwd: project,
      env: { HOME: root, PATH: bare },
      encoding: "utf8",
    });
  const digest = hash("sha256", readFileSync(join(bare, "package-lock.json")));
  expect(call("--check").stdout).toBe(`APPROVAL_REQUIRED ${digest}\n`);
  for (const args of [
    ["--request-install", digest],
    ["setup", "--request-install", digest],
    ["preflight", "--json", "--request-install", digest],
    [`--request-install=${digest}`],
  ]) {
    const result = call(...args);
    expect(result).toMatchObject({ status: 1, stdout: "" });
    expect(result.stderr).toMatch(
      /^Nothing was installed because the Guard \(the approval hook\) did not review/,
    );
  }
  expect(existsSync(data)).toBe(false);
});

it("denies a request for a different lock even if the environment points to a matching file", () => {
  put(join(root, "package-lock.json"), "old");
  const command = `${variables} --request-install ${hash("sha256", "old")}`;
  const answer = JSON.parse(run({ tool_name: "Bash", tool_input: { command } })).hookSpecificOutput;
  expect(answer.permissionDecision).toBe("deny");
  expect(answer.updatedInput).toBeUndefined();
});

it("denies Bash when either required grammar file is unavailable or damaged", () => {
  const folder = join(root, "broken/dist");
  mkdirSync(folder, { recursive: true });
  const hook = join(folder, "guard.mjs");
  copyFileSync(script, hook);
  function check() {
    const event = {
      tool_name: "Bash",
      tool_input: { command: `${variables} --request-install ${fingerprint}` },
    };
    expect(JSON.parse(run(event, hook)).hookSpecificOutput.permissionDecision).toBe("deny");
  }
  check();
  copyFileSync(join(plugin, "dist/web-tree-sitter.wasm"), join(folder, "web-tree-sitter.wasm"));
  put(join(folder, "tree-sitter-bash.wasm"), "corrupt");
  check();
});
it("verifies linked plugin folders against the script's own path", () => {
  const linked = join(root, "linked");
  symlinkSync(plugin, linked);
  const entry = join(linked, "dist/guard.mjs");
  const guide = put(join(linked, "skills/run/SKILL.md"));
  const hidden = put(join(linked, "docs/.private.md"));
  const fake = put(join(root, "skills/run/SKILL.md"));
  const escapedGuide = join(linked, "skills/run/linked.md");
  symlinkSync(fake, escapedGuide);
  const read = (file_path: string, hook = entry) =>
    run({ tool_name: "Read", tool_input: { file_path } }, hook);
  expect(JSON.parse(read(guide)).hookSpecificOutput.permissionDecision).toBe("allow");
  for (const path of [fake, escapedGuide, hidden]) expect(read(path)).toBe("");
  const forged = join(root, "dist/guard.mjs");
  mkdirSync(dirname(forged));
  symlinkSync(script, forged);
  expect(read(fake, forged)).toBe("");
});

it("activates Guard only for intended PreToolUse calls and blocks failed starts", () => {
  const config = JSON.parse(readFileSync("hooks/hooks.json", "utf8"));
  expect(Object.keys(config.hooks)).toEqual(["PreToolUse"]);
  const [rule] = config.hooks.PreToolUse;
  const matcher = new RegExp(rule.matcher);
  for (const tool of [
    "Bash",
    "Edit",
    "Write",
    "MultiEdit",
    "NotebookEdit",
    "Read",
    "Grep",
    "Glob",
    "mcp__jira__create_issue",
    "mcp__Jira__create_issue",
    "mcp__JIRA__create_issue",
    "mcp__plugin_atlassian_atlassian__editJiraIssue",
    "mcp__claude_ai_Atlassian__transition",
    "mcp__claude_ai_Atlassian_Rovo__createJiraIssue",
    "mcp__ATLASSIAN__transition",
    "mcp__plugin_dokimos_dokimos__map_query",
    "mcp__plugin_dokimos_dokimos__browser_snapshot",
    "mcp__plugin_dokimos_dokimos__browser_act",
    "mcp__plugin_dokimos_dokimos__browser_reset",
  ])
    expect(tool).toMatch(matcher);
  for (const tool of [
    "mcp__other__write",
    "mcp__docs__Read",
    "ReadMcpResource",
    "mcp__example__Grep",
    "GlobFiles",
  ])
    expect(tool).not.toMatch(matcher);
  expect(rule.hooks).toEqual([
    {
      type: "command",
      command: `env -u NODE_OPTIONS -u NODE_PATH node "\${CLAUDE_PLUGIN_ROOT}/dist/guard.mjs" || exit 2`,
      timeout: 5,
      onFailure: "block",
    },
  ]);
});
