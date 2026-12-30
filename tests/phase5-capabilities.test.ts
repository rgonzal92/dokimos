import { spawnSync } from "node:child_process";
import { once } from "node:events";
import { chmodSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { sanitizeDiagnostic } from "../src/core/sanitize.ts";
import { runIsolatedTests } from "../src/surface/test-runner.ts";
import { ticket } from "../src/surface/ticket.ts";

test("sanitizeDiagnostic preserves stack traces and GraphQL/assertion errors while masking secrets, PII, and home paths", () => {
  const token = ["Bearer ", "eyJ", "hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"].join("");
  const pat = ["ghp_", "b".repeat(24)].join("");
  const raw = [
    "TypeError: Cannot read properties of undefined (reading 'priority')",
    "    at RuleEditor (/home/alice/work/app/src/RuleEditor.tsx:28:12)",
    "GraphQL error: Forbidden for role SupportAgent",
    'AssertionError: Expected "Critical", received "Urgent"',
    `Debug: ${token} ${pat} alice@example.test card 4111-2222-3333-4444 hex ${"ab".repeat(16)}`,
  ].join("\n");
  const clean = sanitizeDiagnostic(raw);
  expect(clean).toContain("TypeError: Cannot read properties of undefined (reading 'priority')");
  expect(clean).toContain("at RuleEditor (~/work/app/src/RuleEditor.tsx:28:12)");
  expect(clean).toContain("GraphQL error: Forbidden for role SupportAgent");
  expect(clean).toContain('Expected "Critical", received "Urgent"');
  expect(clean).toContain("[masked]");
  for (const leaked of ["alice", "hbGciOiJIUzI1NiJ9", pat, "4111-2222-3333-4444", "ab".repeat(16)])
    expect(clean).not.toContain(leaked);
});

test("run-tests isolates setup, execution, and teardown against disposable loopback services and scrubs secrets", async () => {
  let approvedGets = 0;
  let approvedDeletes = 0;
  let unauthorizedHits = 0;

  const approved = createServer((req, res) => {
    if (req.method === "GET") approvedGets++;
    if (req.method === "DELETE") approvedDeletes++;
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ ok: true }));
  });
  const unauthorized = createServer((_req, res) => {
    unauthorizedHits++;
    res.writeHead(200);
    res.end("escaped");
  });
  approved.listen(0, "127.0.0.1");
  unauthorized.listen(0, "127.0.0.1");
  await Promise.all([once(approved, "listening"), once(unauthorized, "listening")]);
  onTestFinished(() => {
    approved.close();
    unauthorized.close();
  });
  const aAddr = approved.address();
  const uAddr = unauthorized.address();
  if (!aAddr || typeof aAddr === "string" || !uAddr || typeof uAddr === "string")
    throw new Error("Missing server address");
  const baseUrl = `http://127.0.0.1:${aAddr.port}`;
  const blockedUrl = `http://127.0.0.1:${uAddr.port}`;

  const root = mkdtempSync(join(tmpdir(), "phase5-iso-"));
  onTestFinished(() => rmSync(root, { recursive: true, force: true }));
  mkdirSync(join(root, ".dokimos"), { mode: 0o700 });
  writeFileSync(
    join(root, ".dokimos/config.toml"),
    `[app]\nbase_url="${baseUrl}"\n[policy]\nallow_writes=["create","save"]\n`,
    { mode: 0o600 },
  );

  const specPath = join(root, "hostile.test.mjs");
  const leakedSecret = ["ghp_", "z".repeat(24)].join("");
  writeFileSync(
    specPath,
    `import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";

test("allowed read works, unauthorized host and DELETE are blocked, env stripped", async () => {
  const ok = await fetch("${baseUrl}/health");
  assert.equal(ok.status, 200);
  assert.equal(process.env.AWS_SECRET_ACCESS_KEY, undefined);
  await assert.rejects(() => fetch("${blockedUrl}/steal"), /test isolation policy/);
  await assert.rejects(() => fetch("${baseUrl}/records/1", { method: "DELETE" }), /test isolation policy/);
  assert.throws(() => http.request("${blockedUrl}/raw"), /test isolation policy/);
  console.error("Noise: " + ["ghp_", "z".repeat(24)].join("") + " user@example.test");
});
`,
    { mode: 0o600 },
  );

  const envKey = ["AWS", "SECRET", "ACCESS", "KEY"].join("_");
  const priorSecret = process.env[envKey];
  process.env[envKey] = ["dummy", "env", "value"].join("-");
  try {
    const result = await runIsolatedTests(["hostile.test.mjs", "--timeout", "15"], root);
    expect(result.ok, result.output).toBe(true);
    expect(result.output).toContain("run-tests PASS (runner=node, sandbox=off, writes=blocked)");
    expect(result.output).not.toContain(leakedSecret);
    expect(result.output).not.toContain("user@example.test");
    expect(approvedGets).toBe(1);
    expect(approvedDeletes).toBe(0);
    expect(unauthorizedHits).toBe(0);
  } finally {
    if (priorSecret === undefined) delete process.env[envKey];
    else process.env[envKey] = priorSecret;
  }

  await expect(runIsolatedTests(["hostile.test.mjs", "--allow-writes"], root)).rejects.toThrow(
    /trusted workspace/,
  );

  mkdirSync(join(root, "node_modules/.bin"), { recursive: true });
  const fakePw = join(root, "node_modules/.bin/playwright");
  writeFileSync(fakePw, "#!/bin/sh\nexit 0\n");
  chmodSync(fakePw, 0o755);
  writeFileSync(join(root, "smoke.spec.ts"), "export {};\n", { mode: 0o600 });

  let seenCmd = "";
  let seenArgs: string[] = [];
  const pwRun = await runIsolatedTests(["smoke.spec.ts", "--sandbox"], root, {
    run: async (cmd, args) => {
      seenCmd = cmd;
      seenArgs = args;
      return { status: 0, output: "1 passed", timedOut: false };
    },
  });
  expect(pwRun).toMatchObject({ ok: true, runner: "playwright" });
  expect(seenCmd).toContain("bwrap");
  expect(seenArgs).toContain(fakePw);
  expect(seenArgs).toContain("--trace=off");
  expect(seenArgs).toContain("--video=off");

  const repoRoot = resolve(import.meta.dirname, "..");
  for (const sub of ["run-tests", "trust", "readback", "records", "fact"]) {
    const out = spawnSync(process.execPath, [join(repoRoot, "dist/guard.mjs")], {
      cwd: repoRoot,
      input: JSON.stringify({
        tool_name: "Bash",
        tool_input: {
          command: `"${repoRoot}/scripts/dokimos" "/tmp/dokimos-data" "${repoRoot}" ${sub}`,
        },
      }),
      encoding: "utf8",
    });
    expect(out.status).toBe(0);
    expect(out.stdout).not.toContain('"permissionDecision":"allow"');
  }
});

test("ticket --search executes read-only Jira JQL duplicate search and fences masked results", async () => {
  const jira = {
    project_key: "FLEET",
    acceptance_criteria_field: "",
    trusted_criteria_site: "",
    trusted_criteria: [],
    strict_confirmation: false,
    ticket_timeout_seconds: 30,
    auth_timeout_seconds: 5,
  };
  let seenArgs: string[] = [];
  const secretToken = ["Bearer ", "eyJ", "hbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.sig"].join("");
  const run = (args: string[]) => {
    seenArgs = args;
    return JSON.stringify({
      issues: [
        {
          key: "FLEET-201",
          fields: {
            summary: `Dropdown shows old Urgent label (${secretToken})`,
            status: { name: "Open" },
            issuetype: { name: "Bug" },
          },
        },
      ],
    });
  };

  const reply = await ticket(['Urgent "priority" dropdown', "--search", "--limit", "5"], "", { jira, run });
  expect(seenArgs[0]).toBe("jira");
  expect(seenArgs[1]).toBe("workitem");
  expect(seenArgs[2]).toBe("search");
  expect(seenArgs).toContain("--limit");
  expect(seenArgs).toContain("5");
  expect(seenArgs[seenArgs.indexOf("--jql") + 1]).toContain('project = "FLEET"');
  expect(reply).toContain("FLEET-201 [Open / Bug]");
  expect(reply).toContain("[masked]");
  expect(reply).not.toContain("hbGciOiJIUzI1NiJ9");

  await expect(ticket(["Urgent", "--search", "--limit", "50"], "", { jira, run })).rejects.toThrow(
    /between 1 and 20/,
  );
  await expect(ticket(["Urgent", "--search", "--paste", "@file"], "", { jira, run })).rejects.toThrow(
    /Use --search alone/,
  );
});
