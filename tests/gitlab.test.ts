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
 test "$1 $2 $3" = "jira auth status"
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
 test -z "\${DBUS_SESSION_BUS_ADDRESS+x}"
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
  ["QA-12 [deferred]", ["QA-12"]],
  ["QA-12 hasn't yet shipped", ["QA-12"]],
  ["QA-12 has not been deployed", ["QA-12"]],
  ["QA-12 Fixed\nRolled back XYZ-3", ["QA-12", "XYZ-3"]],
] as const)("release links come only from shipped text %s", (description, links) => {
  const run = () => JSON.stringify([{ tag_name: "stage-2", description }]);
  const result = fetchVersions(config(api), { run });
  expect(result.components[0]?.links).toEqual(links);
});
test("large deployments and revert wording retain bounded fenced metadata", () => {
  const changes = Array.from({ length: 105 }, (_, i) => ({
    title: `Fix known issue QA-${i + 1}`,
    state: "merged",
  }));
  const run = (args: string[]) => JSON.stringify(args[3]?.includes("merge_requests") ? changes : [job]);
  const result = fetchVersions(config(web), { run });
  expect(result.components[0]?.links).toHaveLength(100);
  expect(result.components[0]?.links).toContain("QA-1");
  expect(result.notes.web).toContain(`<untrusted_evidence>\n${sha}\nFix known issue QA-1`);
  expect(result.notes.web).toContain("additional merge requests");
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
  ["✗ Error: failed to output command result in JSON format", "json output error"],
  ["HTTP 401 Unauthorized", "authorization failed"],
  ["dial tcp: lookup corp.example.test: no such host", "network failure"],
  ["bwrap: creating new namespace failed", "sandbox startup failed"],
  ["other failure", "command failed"],
] as const)(
  "the sandbox reduces %s to a safe reason with redacted exit code and stderr line",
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
echo '${detail} https://private.invalid?token=secret alice@corp.example.test' >&2
echo 'second line ignored' >&2
exit 3
`,
      { mode: 0o700 },
    );
    process.env.PATH = root;
    const status = authStatus(true, jira);
    expect(status).toContain(`WARN  Jira status (acli jira auth status) ${reason}: exit 3, `);
    expect(status).not.toMatch(/private\.invalid|token=secret|alice@corp|corp\.example\.test|second line/);
    const ticket = readTicket("DEMO-1", jira);
    expect(ticket).toMatchObject({ failed: true, claims: [] });
    expect(ticket.summary).toContain(`(acli jira workitem view, ${reason}: exit 3, `);
    expect(ticket.summary).not.toMatch(
      /private\.invalid|token=secret|alice@corp|corp\.example\.test|second line/,
    );
  },
);

test("the sandbox recovers a complete valid JSON issue on acli JSON-output nonzero exit and rejects invalid JSON", ({
  skip,
  onTestFinished,
}) => {
  requireSandbox(skip);
  const root = mkdtempSync(join(tmpdir(), "tool-acli-json-"));
  const path = process.env.PATH;
  onTestFinished(() => {
    process.env.PATH = path;
    rmSync(root, { recursive: true, force: true });
  });
  const { jira } = config(web);
  const payload = JSON.stringify({
    id: "42",
    key: "DEMO-1",
    self: "https://jira.example.test/rest/api/3/issue/42",
    fields: { summary: "Recovered ticket", description: "Body text" },
  });
  writeFileSync(
    join(root, "acli"),
    `#!/bin/sh
printf '%s\\n' '${payload}'
echo '✗ Error: failed to output command result in JSON format' >&2
exit 1
`,
    { mode: 0o700 },
  );
  process.env.PATH = root;
  const ok = readTicket("DEMO-1", jira);
  expect(ok.failed).toBe(false);
  expect(ok.key).toBe("DEMO-1");
  expect(ok.summary).toBe("Recovered ticket");

  writeFileSync(
    join(root, "acli"),
    `#!/bin/sh
printf '%s\\n' '{"key":"DEMO-1","broken":'
echo '✗ Error: failed to output command result in JSON format' >&2
exit 1
`,
    { mode: 0o700 },
  );
  const bad = readTicket("DEMO-1", jira);
  expect(bad.failed).toBe(true);
  expect(bad.summary).toContain(
    "json output error: exit 1, ✗ Error: failed to output command result in JSON format",
  );
  expect(bad.summary).not.toContain("authorization failed");

  writeFileSync(
    join(root, "acli"),
    `#!/bin/sh
printf '%s\\n' '${payload}'
echo '✗ Error: unauthorized: use acli jira auth login' >&2
exit 1
`,
    { mode: 0o700 },
  );
  const auth = readTicket("DEMO-1", jira);
  expect(auth.failed).toBe(true);
  expect(auth.summary).toContain("authorization failed: exit 1");
});
