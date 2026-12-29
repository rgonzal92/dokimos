import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { loadConfig } from "../src/core/config.ts";
import { fetchVersions } from "../src/gitlab/client.ts";
import { authStatus, readTicket } from "../src/jira/client.ts";

const sha = "a".repeat(40),
  merge = "b".repeat(40);
const web = 'project="team/web"\nenvironment="staging"\nid="web"';
const api = 'project="team/sub/api"\nrelease_prefix="stage-"\nid="api"';
function config(...targets: string[]) {
  const root = mkdtempSync(join(tmpdir(), "gitlab-"));
  onTestFinished(() => rmSync(root, { recursive: true, force: true }));
  const path = join(root, "config.toml");
  writeFileSync(
    path,
    '[app]\nbase_url="https://app.example.test"\n' +
      targets.map((t) => `[[gitlab.components]]\nhost="gitlab.example.test"\n${t}\n`).join(""),
  );
  return loadConfig(path);
}
const job = { id: 7, sha, ref: "main", status: "success", environment: { name: "staging" } };
const now = 1797782400000;
test("only a successful staging deployment links merged work and complete key tokens", () => {
  const calls: string[][] = [];
  const run = (args: string[]) => {
    calls.push(args);
    return JSON.stringify(
      args[3]?.includes("merge_requests")
        ? [
            {
              state: "merged",
              title: "QA-12a XQA-12 and QA-12\u200b3",
              source_branch: "fix/QA-45-error",
              merge_commit_sha: merge,
            },
            { state: "opened", title: "QA-91" },
          ]
        : [
            { ...job, sha: merge, status: "running" },
            { ...job, sha: merge, environment: { name: "production" } },
            job,
          ],
    );
  };
  const result = fetchVersions(config(web), { run, now: () => now });
  expect(result.components).toEqual([
    {
      component: "web",
      environment: "https://app.example.test",
      observed_ms: now,
      source: "history",
      revision: sha,
      correction: "",
      links: [sha, merge, "XQA-12", "QA-123", "QA-45"],
    },
  ]);
  expect(calls).toEqual(
    [
      "deployments?environment=staging&status=success&order_by=finished_at&sort=desc&per_page=5",
      "deployments/7/merge_requests?per_page=100",
    ].map((path) => ["api", "--hostname", "gitlab.example.test", `projects/team%2Fweb/${path}`]),
  );
});
function requireSandbox(skip: (reason: string) => void) {
  if (!existsSync("/usr/bin/bwrap")) skip("Bubblewrap unavailable");
  const probe = spawnSync(
    "/usr/bin/bwrap",
    ["--unshare-all", "--unshare-user", "--disable-userns", "--info-fd", "1", "--", "/missing"],
    { cwd: "/", env: {}, timeout: 3000 },
  );
  if (!probe.stdout.length && probe.stderr.includes("namespace")) skip("Host does not allow user namespaces");
}
test("real sandboxes expose only the selected read-only settings and hide the workspace and ambient variables", ({
  onTestFinished,
  skip,
}) => {
  requireSandbox(skip);
  const root = mkdtempSync(join(tmpdir(), "tool-glab-"));
  onTestFinished(() => rmSync(root, { recursive: true, force: true }));
  const path = process.env.PATH;
  const old = process.env.DOKIMOS_SYNTHETIC_MARKER;
  process.env.PATH = root;
  process.env.DOKIMOS_SYNTHETIC_MARKER = "synthetic";
  try {
    for (const name of ["acli", "glab-cli"]) {
      const folder = join(homedir(), ".config", name);
      mkdirSync(folder, { recursive: true });
      writeFileSync(join(folder, "synthetic.marker"), "synthetic");
    }
    writeFileSync(
      join(root, "acli"),
      `#!/bin/sh
 set -eu
 test "$1 $2" = "auth status"
 test -f "$HOME/.config/acli/synthetic.marker"
 test ! -e "$HOME/.config/glab-cli"
 test ! -w "$HOME/.config/acli/synthetic.marker"
 test ! -e "$HOME/.local/share/dokimos"
 echo 'Site: jira.example.test'
 `,
      { mode: 0o700 },
    );
    writeFileSync(
      join(root, "glab"),
      `#!/bin/sh
 set -eu
 test "$PWD" = /
 test ! -e "${process.cwd()}"
 test -f "$HOME/.config/glab-cli/synthetic.marker"
 test ! -e "$HOME/.config/acli"
 test ! -w "$HOME/.config/glab-cli/synthetic.marker"
 test -z "\${DOKIMOS_SYNTHETIC_MARKER+x}"
 test "$GLAB_ENABLE_CI_AUTOLOGIN" = false
 test "$1" = api
 test "$2" = --hostname
 test "$3" = gitlab.example.test
 test "$#" = 4
 echo '[]'
 `,
      { mode: 0o700 },
    );
    expect(fetchVersions(config(web)).unrecorded).toEqual({ web: "No successful deployment found." });
    expect(authStatus(true, config(web).jira)).toContain("https://jira.example.test");
  } finally {
    process.env.PATH = path;
    if (old === undefined) delete process.env.DOKIMOS_SYNTHETIC_MARKER;
    else process.env.DOKIMOS_SYNTHETIC_MARKER = old;
  }
});
test("the latest matching published release can follow 20 other tags and an unreadable component", () => {
  const run = (args: string[]) => {
    const path = args[3] ?? "";
    if (path.includes("deployments")) throw Error("untrusted");
    if (path.endsWith("page=1"))
      return JSON.stringify(Array.from({ length: 20 }, (_, i) => ({ tag_name: `nightly-${i}` })));
    return JSON.stringify([
      { tag_name: "stage-next", upcoming_release: true },
      { tag_name: "stage-soon", released_at: "2099-01-01T00:00:00Z" },
      {
        tag_name: "stage-current",
        commit: { id: sha },
        released_at: "2025-01-01T00:00:00Z",
        description: "QA-52 fixed",
      },
    ]);
  };
  const result = fetchVersions(config(web, api), { run, now: () => now });
  expect(result.unrecorded).toEqual({ web: "Cannot run glab." });
  expect(result.components).toMatchObject([
    { component: "api", revision: "stage-current", links: [sha, "QA-52"] },
  ]);
});
test.each([
  ["- [x] ~~QA-12~~ replaced by XYZ-3", ["XYZ-3"]],
  ["- [ ] Remaining work\n  - QA-12 Fix total\n- [x] XYZ-3", ["XYZ-3"]],
  ["1. [ ] Fix total\r\n   QA-12\r\n2. [x] XYZ-3", ["XYZ-3"]],
  ["<!--\n- [x] QA-12 Fix total\n-->\n- [x] XYZ-3", ["XYZ-3"]],
  ["QA-12 fixed deferred loading", ["QA-12"]],
  ["QA-12 [deferred]", []],
  ["QA-12 hasn't yet shipped", []],
  ["QA-12 has not been deployed", []],
  ["QA-12 Fixed\nRolled back XYZ-3", []],
] as const)("release links come only from shipped text %s", (description, links) => {
  const run = () => JSON.stringify([{ tag_name: "stage-2", description }]);
  const result = fetchVersions(config(api), { run });
  expect(result.components[0]?.links).toEqual(links);
});
test("a missing or reverted merge list keeps the version without claiming a fix", () => {
  for (const changes of [
    Array(100).fill({ title: "QA-12", state: "merged" }),
    [{ title: "Revert QA-12", state: "merged" }],
    {},
  ]) {
    const run = (args: string[]) =>
      JSON.stringify(args[3]?.includes("merges") || args[3]?.includes("merge_requests") ? changes : [job]);
    const result = fetchVersions(config(web), { run });
    expect(result.components).toMatchObject([{ revision: sha, links: [] }]);
    expect(result.notes.web).toMatch(/GitLab/);
  }
});
test("one timed out component leaves the next its share of the total timeout", () => {
  let at = 0;
  const requests: number[] = [];
  const run = (_: string[], timeout: number) => {
    at += timeout;
    requests.push(timeout);
    throw Object.assign(new Error("do not print"), { code: "ETIMEDOUT" });
  };
  const result = fetchVersions(config(web, api), { run, clock: () => at });
  expect(requests).toEqual([10000, 10000]);
  expect(result.unrecorded).toEqual({
    web: "GitLab did not answer in time.",
    api: "GitLab did not answer in time.",
  });
});

test.for([
  ["Read-only file system", "read-only filesystem"],
  ["failed to open keyring", "keyring unavailable"],
  ["HTTP 401 Unauthorized", "authorization failed"],
  ["dial tcp: no such host", "network failure"],
  ["bwrap: creating new namespace failed", "sandbox startup failed"],
  ["other failure", "command failed"],
] as const)(
  "the sandbox reduces %s to a safe reason for status and ticket reads",
  ([detail, reason], { skip, onTestFinished }) => {
    requireSandbox(skip);
    const root = mkdtempSync(join(tmpdir(), "tool-acli-"));
    const path = process.env.PATH;
    onTestFinished(() => {
      process.env.PATH = path;
      rmSync(root, { recursive: true, force: true });
    });
    const { jira } = config(web);
    writeFileSync(
      join(root, "acli"),
      `#!/bin/sh
echo '${detail} https://private.invalid?token=secret' >&2
exit 3
`,
      { mode: 0o700 },
    );
    process.env.PATH = root;
    expect(authStatus(true, jira)).toBe(`WARN  Jira status (acli auth status) ${reason}`);
    expect(readTicket("DEMO-1", jira)).toMatchObject({
      failed: true,
      claims: [],
      summary: `[WARN] Jira read unavailable (acli jira workitem view, ${reason}). Use --paste @file.`,
    });
  },
);
