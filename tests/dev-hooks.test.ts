import { execFileSync, spawnSync } from "node:child_process";
import {
  copyFileSync,
  cpSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { expect, onTestFinished, test } from "vitest";

function workspace() {
  const root = mkdtempSync(join(tmpdir(), "dev-hooks-"));
  onTestFinished(() => rmSync(root, { recursive: true }));
  const app = join(root, "app");
  execFileSync("git", ["clone", "--local", "--shared", "--quiet", "--no-checkout", ".", app], {
    timeout: 10000,
  });
  mkdirSync(join(app, "scripts"));
  for (const file of [
    "dev-hooks.ts",
    "budget.ts",
    "review.ts",
    "pr-requests.ts",
    "budget-guard",
    "check-before-review",
    "check-before-stop",
    "lint-edited",
    "check-release.ts",
    "check-budgets.ts",
    "measure.ts",
    "public-files.ts",
    "release.ts",
    "weak-tests.ts",
    "layers.json",
  ]) {
    copyFileSync(join("scripts", file), join(app, "scripts", file));
  }
  cpSync("dist", join(app, "dist"), { recursive: true });
  symlinkSync(resolve("node_modules"), join(root, "node_modules"));
  const run = (script: string, event: object, env: Record<string, string> = {}) =>
    spawnSync(process.execPath, [join(app, "scripts", script)], {
      input: JSON.stringify({ cwd: app, session_id: "session", turn_id: "before", ...event }),
      encoding: "utf8",
      timeout: 10000,
      cwd: app,
      env: { HOME: root, PATH: `${root}:${process.env.PATH}`, ...env },
    });
  return { root, app, run };
}
function patch(body: string) {
  return { tool_name: "apply_patch", tool_input: { command: `*** Begin Patch\n${body}\n*** End Patch` } };
}
test("the production cap requires one user grant per worktree, turn and exact change", () => {
  const { run } = workspace();
  const guard = (event: object) => run("budget-guard", event);
  const edit = (amount: string) =>
    patch(
      `*** Update File: scripts/check-release.ts\n@@\n-export const LINE_LIMIT = 34_000;\n+export const LINE_LIMIT = ${amount};`,
    );
  const request = edit("35_000");
  expect(guard(request).status).toBe(2);
  expect(guard({ hook_event_name: "UserPromptSubmit", prompt: "Do I approve line cap 35,000?" }).status).toBe(
    0,
  );
  expect(guard(request).status).toBe(2);
  expect(guard({ hook_event_name: "UserPromptSubmit", prompt: "Approve line cap 35,000" }).status).toBe(0);
  expect(guard({ ...request, turn_id: "after" }).status).toBe(2);
  expect(guard({ ...request, session_id: "other" }).status).toBe(2);
  expect(guard(edit("33_000")).status).toBe(2);
  expect(guard(edit("35_000 + 1")).status).toBe(2);
  expect(guard(patch("*** Delete File: scripts/check-release.ts")).status).toBe(2);
  const mixed = patch(`${request.tool_input.command}\n*** Update File: tests/size_baseline.json\n@@\n+[]`);
  expect(guard(mixed).stderr).toContain("size_baseline.json");
  expect(guard(request).status).toBe(0);
  expect(guard(request).status).toBe(2);
}, 15000);
test("Claude asks about raised budgets and Codex checks every edited file", () => {
  const { app, run } = workspace();
  const guard = (event: object) => run("budget-guard", event);
  const name = "scripts/check-budgets.ts";
  const old = /const PATCH_LIMIT = (\d+);/.exec(readFileSync(join(app, name), "utf8"))?.[0];
  expect(old).toBeDefined();
  const change = {
    tool_name: "Edit",
    tool_input: { file_path: name, old_string: old, new_string: "const PATCH_LIMIT = 99;" },
  };
  const answer = JSON.parse(guard(change).stdout).hookSpecificOutput;
  expect(answer.permissionDecision).toBe("ask");
  expect(answer.permissionDecisionReason).toContain("PATCH_LIMIT");
  const edit = (n: number) =>
    guard(
      patch(`*** Add File: notes.md\n+hi\n*** Update File: ${name}\n@@\n-${old}\n+const PATCH_LIMIT = ${n};`),
    );
  expect(edit(99).status).toBe(2);
  expect(edit(0).status).toBe(0);
  expect(run("check-before-stop", { stop_hook_active: true }).status).toBe(0);
});
test("review hooks check a real Git worktree and compare both refs through a local fake of gh", () => {
  const { app, root, run } = workspace();
  const git = (...args: string[]) =>
    execFileSync("git", args, { encoding: "utf8", cwd: app, timeout: 5000 }).trim();
  const linked = join(root, "other worktree");
  git("worktree", "add", "--quiet", "-b", "fix/answer", linked);
  const head = git("rev-parse", "HEAD"),
    base = head;
  git("update-ref", "refs/remotes/origin/main", base);
  const pr = {
    headRefName: "fix/answer",
    headRefOid: head,
    baseRefName: "main",
    baseRefOid: base,
    isCrossRepository: false,
  };
  const repo = {
    url: "https://example.test/demo/dokimos",
    nameWithOwner: "demo/dokimos",
    defaultBranchRef: { name: "main" },
  };
  writeFileSync(
    join(root, "gh"),
    `#!/bin/sh\ncase "$1 $2" in\n'repo view') echo '${JSON.stringify(repo)}';;\n'pr view') [ "$3" = 42 ] && echo "$FIXTURE_PR";;\n*)exit 1;;\nesac\n`,
    { mode: 0o700 },
  );
  const runReview = (cmd: string, change: object = {}) =>
    run(
      "check-before-review",
      { tool_name: "exec_command", tool_input: { cmd, workdir: linked } },
      { FIXTURE_PR: JSON.stringify({ ...pr, ...change }) },
    );
  expect(runReview("gh pr ready 42").status).toBe(0);
  expect(runReview("gh pr merge --rebase 42", { headRefOid: "wrong" }).status).toBe(2);
  expect(runReview("gh pr merge --rebase 42", { baseRefOid: "wrong" }).status).toBe(2);
  for (const cmd of [
    "gh pr merge 42 --rebase 2>&1 | tail -3",
    "2>/dev/null gh pr merge 42 --rebase",
    "{ gh pr merge 42; }",
    "cd . && gh pr merge 42 --body-file - <<'EOF'\nDon't stop\nEOF",
    'gh pr merge 42 "--subject=$S"',
    "gh pr merge -sd 42 -t title",
  ]) {
    expect(runReview(cmd).stderr, cmd).toBe("");
    expect(runReview(cmd, { headRefOid: "wrong" }).stderr, cmd).toContain("PR head differs");
  }
  for (const cmd of [
    "gh pr merge > >(tee log) 99",
    "gh pr merge 42 99>out",
    "{ gh pr merge 99; }",
    "gh pr --repo other/repo merge 42",
    "gh pr merge 42 -Rother/repo",
    "gh pr merge -sRother/repo 42",
    'gh pr merge 42 "--repo=$R"',
    'gh pr create "--head=$BR" --fill',
    "gh pr merge -s 99",
    "gh pr merge -m 99",
    "cd / && gh pr merge 42",
    "export GH_REPO=other/repo; gh pr merge 42",
  ])
    expect(runReview(cmd).status, cmd).toBe(2);
  expect(runReview("gh pr merge 42 --body-file <(echo hi)").stderr).toBe("");
  expect(runReview("f() { gh pr merge 42; }").stderr).toContain("plain gh pr command");
  expect(runReview("gh pr merge 42 43 2>&1").stderr).toContain('Unexpected argument "43"');
  expect(runReview("gh pr merge 42 '>'").stderr).toContain('Unexpected argument ">"');
  expect(runReview("GH_REPO=other/repo gh pr ready 1").status).toBe(2);
  expect(runReview("gh pr create --head main").status).toBe(2);
  writeFileSync(join(linked, "pending.ts"), "hello");
  for (const cmd of [
    "gh pr create --draft",
    "gh pr create -fd",
    "gh pr create --draft --body-file - <<'EOF'\nhi\nEOF",
    "gh pr create --dry-run",
    "echo 'gh pr merge 42'",
    "gh pr ready --undo",
    "gh pr create --draft --body-file <(echo hi)",
  ])
    expect(runReview(cmd).stderr, cmd).toBe("");
  for (const cmd of [
    "true && gh pr create --draft=false --title 'quoted --draft'",
    "gh pr ready 42",
    "gh pr merge --rebase 42",
    "gh pr merge --rebase 42 2>&1",
    "gh pr create --title $(date +%F)-feed --body x",
    "gh pr create -d=false --fill",
  ])
    expect(runReview(cmd).stderr, cmd).toContain("clean worktree");
  rmSync(join(root, "node_modules"));
  expect(runReview("gh pr merge 42").status).toBe(2);
  expect(runReview("gh pr merge 42").stderr).toContain("npm ci");
  expect(runReview("gh pr view 42").status).toBe(0);
}, 30000);

test("Codex and Claude use the same four Node hooks, including the approval capture for Codex", () => {
  const commands = (path: string) => {
    const { hooks } = JSON.parse(readFileSync(path, "utf8"));
    type Config = { hooks: { command: string }[] }[];
    return Object.fromEntries(
      Object.entries(hooks as Record<string, Config>).map(([name, entries]) => [
        name,
        entries.flatMap((row) =>
          row.hooks.map((h) => {
            expect(h.command).toMatch(/\bnode /);
            return h.command.match(/scripts\/[\w-]+/)?.[0];
          }),
        ),
      ]),
    );
  };
  const { UserPromptSubmit, ...rest } = commands(".codex/hooks.json");
  expect(UserPromptSubmit).toEqual(["scripts/budget-guard"]);
  expect(rest).toEqual(commands(".claude/settings.json"));
  expect(rest.PreToolUse).toEqual(["scripts/budget-guard", "scripts/check-before-review"]);
  expect(rest.Stop).toEqual(["scripts/check-before-stop"]);
  expect(rest.PostToolUse).toEqual(["scripts/lint-edited"]);
});
test("standalone setup refuses an existing launcher before attempting installation", () => {
  const { app, root } = workspace();
  const local = join(root, ".local/bin");
  mkdirSync(local, { recursive: true });
  const path = join(local, "dokimos");
  writeFileSync(path, "existing");
  for (const name of ["setup.sh", "setup.ts"]) copyFileSync(`scripts/${name}`, join(app, "scripts", name));
  const result = spawnSync("sh", ["scripts/setup.sh"], {
    cwd: app,
    encoding: "utf8",
    env: { HOME: root, PATH: process.env.PATH },
    timeout: 5000,
  });
  expect(result.status).toBe(1);
  expect(result.stderr).toContain("existing");
  expect(readFileSync(path, "utf8")).toBe("existing");
});

test("edit hooks flag both files, skip deleted paths and enforce the assertion checks", () => {
  const { app, run } = workspace();
  mkdirSync(join(app, "docs/adr"), { recursive: true });
  mkdirSync(join(app, "tests"));
  copyFileSync("biome.json", join(app, "biome.json"));
  symlinkSync(join(process.cwd(), "node_modules"), join(app, "node_modules"));
  for (const file of ["first", "second"])
    writeFileSync(join(app, "tests", `${file}.test.ts`), `test("${file}", () => run());\n`);
  const result = run(
    "lint-edited",
    patch(
      "*** Delete File: tests/gone.test.ts\n*** Update File: tests/first.test.ts\n@@\n+run();\n*** Add File: tests/second.test.ts\n+run();",
    ),
  );
  expect(result.status).toBe(2);
  expect(result.stderr).toContain("first.test.ts");
  expect(result.stderr).toContain("second.test.ts");
  expect(result.stderr).not.toContain("gone.test.ts");
  const stop = run("check-before-stop", {});
  expect(stop.status).toBe(2);
  expect(stop.stderr).toContain("scripts/check failed");
  expect(run("check-before-stop", { stop_hook_active: true }).status).toBe(0);
}, 15000);
