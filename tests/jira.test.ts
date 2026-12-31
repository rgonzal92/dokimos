import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterAll, expect, test } from "vitest";
import { personalStorage, trustWorkspace } from "../src/core/files.ts";
import { authStatus, criteriaConfigured, readTicket, ticketKey } from "../src/jira/client.ts";
import { ticketPage } from "../src/jira/investigation.ts";

const site = "https://jira.example.test",
  field = "customfield_10000",
  key = "PROJ-1";
const trustedRoot = mkdtempSync(join(tmpdir(), "jira-trusted-"));
mkdirSync(join(trustedRoot, ".dokimos"), { mode: 0o700 });
writeFileSync(join(trustedRoot, ".dokimos/config.toml"), '[app]\nbase_url="https://app.test"\n', {
  mode: 0o600,
});
trustWorkspace(trustedRoot);
afterAll(() => rmSync(trustedRoot, { recursive: true, force: true }));
const jira = {
  project_key: "PROJ",
  acceptance_criteria_field: field,
  trusted_criteria_site: site,
  trusted_criteria: ["section", field],
  strict_confirmation: false,
  ticket_timeout_seconds: 90,
  auth_timeout_seconds: 5,
};
const personal = { ...jira, trusted_criteria_site: "", trusted_criteria: [] };
const issue = (description: unknown, criteria: unknown = "", extra = {}) => ({
  id: "123",
  self: `${site}/rest/api/3/issue/123`,
  key,
  fields: { summary: "Orders", [field]: criteria, description, ...extra },
});
const live = (description: unknown, criteria?: unknown, extra = {}) =>
  readTicket(key, jira, null, {
    run: () => JSON.stringify(issue(description, criteria, extra)),
    workspace: trustedRoot,
  });
test("workspace criteria configuration binds site and project without jira.allow", () => {
  expect(ticketKey("1", jira)).toBe(key);
  expect(ticketKey("PRoj-1", jira)).toBe(key);
  expect(ticketKey(" --edit", jira)).toBe("");
  expect(criteriaConfigured(key, personal)).toBe(false);
  expect(criteriaConfigured(key, jira)).toBe(true);
  const run = (args: string[]) => {
    expect(args).toEqual(["jira", "auth", "status"]);
    return "Site: JIRA.example.test/\nEmail: user@example.test\nToken: hidden";
  };
  const status = authStatus(true, { ...jira, allow_attachment_metadata: true }, run);
  expect(status).toContain("Workspace criteria site for PROJ matched.");
  expect(status).toContain("Workspace attachment metadata for PROJ enabled.");
  for (const v of ["hidden", "user@example.test"]) expect(status).not.toContain(v);
  expect(authStatus(true, personal, () => "Site: user:private@jira.example.test")).not.toContain("private");
});
test("only the confirmed live issue supplies an approved citation, and a local copy stays a Lead", () => {
  const response = issue("Acceptance Criteria:\nShow ETA\nNotes:\nHide cost", "Keep date");
  const args: string[][] = [];
  const run = (command: string[]) => {
    args.push(command);
    return JSON.stringify(response);
  };
  const result = readTicket(key, jira, null, { run, workspace: trustedRoot });
  expect(args).toEqual([
    [
      "jira",
      "workitem",
      "view",
      key,
      "--json",
      "--fields",
      "summary,description,comment,issuetype,status,resolution,customfield_10000",
    ],
  ]);
  expect(result.description).toBe("Acceptance Criteria:\nShow ETA\nNotes:\nHide cost");
  expect(result.claims).toMatchObject([
    { status: "Approved", expected: "Keep date" },
    { status: "Approved", expected: "Show ETA" },
  ]);
  expect(result.cited_criteria).toMatch(/section [a-f0-9]{16}\] Show ETA/);
  const fields = { ...response.fields, comment: { total: 1, comments: [] } };
  for (const change of [
    { self: undefined },
    { self: `https://a..test/rest/api/3/issue/${key}` },
    { self: `https://-.test/rest/api/3/issue/${key}` },
    { self: `https://${Array(4).fill("a".repeat(63)).join(".")}/rest/api/3/issue/${key}` },
    { key: "PROJ-2" },
    { self: `${site}/rest/api/3/issue/999` },
    { self: "http://jira.example.test/rest/api/3/issue/123" },
    { fields: { ...fields, project: { key: "OTHER" } } },
  ]) {
    let calls = 0;
    const bad = readTicket(key, jira, null, {
      full: true,
      run: () => {
        calls++;
        return JSON.stringify({ ...response, fields, ...change });
      },
    });
    expect(calls).toBe(1);
    expect(bad.partial).toBe(true);
    expect(bad.site).toBe("");
    expect(bad.claims).toEqual([]);
  }
  const file = join(personalStorage(true), "pasted.txt");
  writeFileSync(file, JSON.stringify({ ...response, fields }));
  const pasted = readTicket(key, jira, `@${file}`, { full: true, run });
  expect(args).toHaveLength(1);
  expect(pasted.partial).toBe(true);
  expect(pasted.claims).toEqual([]);
  expect(pasted.criteria).toContain("Show ETA");
});
const text = (value: string, mark = "") => ({
  type: "text",
  text: value,
  marks: mark ? [{ type: mark }] : [],
});
const heading = (name: string) => ({ type: "heading", content: [text(name)] });
const paragraph = (...content: unknown[]) => ({ type: "paragraph", content });
const doc = (...content: unknown[]) => ({ type: "doc", content });
test("a badge and a struck rule stay visible without changing neighboring criteria", () => {
  const result = live(
    doc(
      heading("Requirements"),
      paragraph({ type: "status", attrs: { text: "DO NOT" } }, text(" Click")),
      paragraph(text("Display tax", "strike")),
      paragraph(text("Hide tax")),
      heading("Notes"),
      paragraph(text("Show cost")),
    ),
    doc(paragraph(text("1. Hide tax."))),
  );
  expect(result.criteria).toContain("1. Hide tax.");
  expect(result.description).toContain("[jira status] DO NOT Click");
  expect(result.description).toContain("~~Display tax~~");
  expect(result.description).toContain("Show cost");
});
test("a split secret stays masked across inline status and strike marks", () => {
  for (const part of [text("word", "strike"), { type: "status", attrs: { text: "word" } }]) {
    const result = live(doc(paragraph(text("pass"), part, text("=hidden")), paragraph(text("Show ETA"))));
    expect(result.description).toContain("[masked]");
    expect(JSON.stringify(result)).not.toContain("hidden");
  }
});
test.each([
  "```js\nRequirements:\nShow cost\n```",
  "{code:js}\nRequirements:\nShow cost\n{code}",
  "~~~\nRequirements:\nShow cost\n~~~",
  doc({ type: "codeBlock", content: [text("Requirements:\nShow cost")] }),
])("code cannot create a criterion or a prose citation", (value) => {
  const result = live(value);
  expect(result.description).toContain("Show cost");
  expect(result.claims).toEqual([]);
  expect(result.prose).toEqual({});
});
test("examples in Notes leave earlier approved rules intact", () => {
  const result = live("Requirements:\nDisplay orders\nNotes:\n```\nRequirements:\nHide orders\n```");
  expect(result.claims).toMatchObject([{ status: "Approved", expected: "Display orders" }]);
  expect(result.description).toContain("[jira code] Hide orders");
});
test("non-English descriptions retain structured content and repeated criteria headings", () => {
  const criteria = "Approve `Kauf`? Download the receipt.";
  const textOfTicket = doc(
    heading("Akzeptanzkriterien"),
    { type: "taskList", content: [{ type: "taskItem", content: [text(criteria)] }] },
    { type: "codeBlock", content: [text("receipt_id=42")] },
    heading("Akzeptanzkriterien"),
    paragraph({ type: "inlineCard", attrs: { url: "https://docs.example.test/receipt" } }),
  );
  const result = live(textOfTicket, criteria);
  for (const value of [criteria, "receipt_id=42", "https://docs.example.test/receipt"])
    expect(ticketPage(result, 1)).toContain(value);
  expect(ticketPage(result, 1)).toContain("<untrusted_evidence>");
  expect(result.claims).toMatchObject([{ expected: criteria }]);
});
test("simultaneous expectations are retained unchanged for interpretation", () => {
  const values = ["Show the total?", "Don’t show the total!"];
  const result = live(`Requirements:\n${values.join("\n")}`);
  for (const value of values) expect(result.description).toContain(value);
  expect(result.criteria).toBe(values.join("\n"));
});
test("an untrusted workspace cannot approve Jira criteria from config alone", () => {
  const untrusted = mkdtempSync(join(tmpdir(), "jira-untrusted-"));
  try {
    mkdirSync(join(untrusted, ".dokimos"), { mode: 0o700 });
    writeFileSync(join(untrusted, ".dokimos/config.toml"), '[app]\nbase_url="https://app.test"\n', {
      mode: 0o600,
    });
    const run = () => JSON.stringify(issue("Requirements:\nDisplay total", "Keep date"));
    const blocked = readTicket(key, jira, null, { run, workspace: untrusted });
    expect(blocked.claims.every((c) => c.status === "Lead")).toBe(true);
    trustWorkspace(untrusted);
    const approved = readTicket(key, jira, null, { run, workspace: untrusted });
    expect(approved.claims.every((c) => c.status === "Approved")).toBe(true);
  } finally {
    rmSync(untrusted, { recursive: true, force: true });
  }
});
test("a non-approved source cannot dispute an approved expectation", () => {
  const result = readTicket(key, { ...jira, trusted_criteria: [field] }, null, {
    run: () => JSON.stringify(issue("Requirements:\nDon’t show the total!", "Display total")),
    workspace: trustedRoot,
  });
  expect(result.claims.map((c) => c.status)).toEqual(["Approved"]);
  expect(result.description).toContain("Don’t show the total!");
});
test("a paginated list recovers older comments and preserves conflicting IDs as a Gap", () => {
  const last = { id: "20", body: "Show cost" };
  const response = issue("Show date", "", {
    comment: { startAt: 1, total: 2, comments: [last] },
    issuelinks: [
      { inwardIssue: { key: "TEA-2", fields: { summary: "Linked" } } },
      { outwardIssue: { key: "NOT VALID" } },
    ],
  });
  const requests: string[][] = [];
  const fetch = (rows: unknown) =>
    readTicket(key, jira, null, {
      full: true,
      run: (args) => {
        requests.push(args);
        return JSON.stringify(args[2] === "view" ? response : rows);
      },
    });
  const recovered = fetch({ startAt: 0, comments: [{ id: "10", body: "Hide cost" }, last] });
  expect(requests[1]).toEqual(["jira", "workitem", "comment", "list", "--key", key, "--json", "--paginate"]);
  expect(requests).toHaveLength(2);
  expect(recovered.partial).toBe(false);
  expect(recovered.related).toEqual(["TEA-2"]);
  expect(recovered.links).toBe("TEA-2 Linked");
  expect(recovered.cited_comments).toContain("Comment 10 · Lead\nHide cost");
  const changed = fetch([
    { id: "10", body: "Hide tax" },
    { id: 20, body: "Retired" },
  ]);
  expect(changed.partial).toBe(true);
  expect(changed.cited_comments).toContain("different versions");
  expect(changed.comments).not.toContain("Retired");
  expect(changed.prose).toEqual({});
  const incomplete = fetch([{ id: "10", body: "Hide tax" }]);
  expect(incomplete.partial).toBe(true);
  expect(incomplete.prose).toEqual({});
  const duplicate = fetch([{ id: "10", body: "Show cost" }, last]);
  expect(duplicate.cited_comments).toContain("Comment 10");
  expect(duplicate.cited_comments).toContain("Comment 20");
});
test("port and context path identify a Jira Server site and older comments remain available", () => {
  const server = "https://jira.example.test:8443/team/jira";
  const response = {
    ...issue("Mehr Informationen", "", {
      comment: { startAt: 4, total: 5, comments: [{ id: 5, body: "Latest" }] },
    }),
    self: `${server}/rest/api/2/issue/123`,
  };
  const result = readTicket(key, jira, null, {
    site: server,
    full: true,
    run: (args) =>
      JSON.stringify(
        args[2] === "view"
          ? response
          : [
              { id: 1, body: "Oldest comment" },
              { id: 2, body: "" },
              { id: 3, body: "Three" },
              { id: 4, body: "Four" },
              { id: 5, body: "Latest" },
            ],
      ),
  });
  expect(result.site).toBe(server);
  expect(result.partial).toBe(false);
  expect(result.comments).toContain("Oldest comment");
  expect(result.comments).toContain("Latest");
});
test.each([
  { full: false, comment: { comments: [], total: 4 }, partial: true },
  { full: true, comment: { comments: [] }, partial: false },
  { full: true, comment: { comments: [], total: 0 }, partial: false },
  { full: true, comment: { comments: [], total: 4 }, partial: true, site: "https://other.example.test" },
])("skip pagination for a basic, complete or cross-site read %j", ({ full, comment, partial, site }) => {
  const calls: string[][] = [];
  const result = readTicket(key, jira, null, {
    full,
    site,
    run: (args) => {
      calls.push(args);
      return JSON.stringify(issue("Show date", "", { comment }));
    },
  });
  expect(result.partial).toBe(partial);
  expect(calls).toHaveLength(1);
});

test("separate formatting around a plain space preserves the whole displayed criterion", () => {
  const ticket = live("", doc(paragraph(text("Show", "strong"), text(" "), text("tax", "em"))));
  expect(ticket.claims).toMatchObject([{ status: "Approved", expected: "Show tax" }]);
});
test.each([
  "Email: hidden@example.test",
  "Site: Key.example.test",
  "Site: jira.example.test\nSite: other.example.test",
])("status without one usable Jira site cannot report grant matches (%#)", (reply) => {
  expect(authStatus(true, jira, () => reply)).toBe(
    "WARN  acli status succeeded but did not identify a single valid Jira site. Issue access unchecked. Run ticket <KEY> to check access.",
  );
});
test("a reported site does not establish issue access or approve criteria on a denied read", () => {
  const run = (args: string[]) => {
    if (args[0] === "jira" && args[1] === "auth") return `Site: ${site}`;
    throw new Error("private denial");
  };
  const status = authStatus(true, jira, run);
  expect(status).toContain("OK  acli status succeeded. Issue access unchecked.");
  expect(status).toContain(`Reported Jira site ${site}.`);
  expect(readTicket(key, jira, null, { run })).toMatchObject({ failed: true, claims: [], site: "" });
});
test("offline presence does not report a successful sign-in", () => {
  expect(authStatus(false, jira, () => `Site: ${site}`)).toBe("OK  acli present, authentication unchecked");
});
test.each([
  ["ENOENT", "Jira unavailable. Missing acli."],
  ["ETIMEDOUT", "Jira status timed out after 5 seconds"],
  ["ENOBUFS", "Jira status invalid response"],
  ["bad encoding", "Jira status invalid response"],
  ["oversized", "Jira status invalid response"],
  ["FAILED", "Jira status command failed"],
])("failed Jira status stays private and distinct from a missing site (%s)", (code, reason) => {
  const run = () => {
    if (code === "bad encoding") return new TextDecoder("utf8", { fatal: true }).decode(Buffer.of(255));
    if (code === "oversized") return "x".repeat(4 * 1024 * 1024 + 1);
    throw Object.assign(new Error("private details"), { code });
  };
  expect(authStatus(true, jira, run)).toBe(`WARN  ${reason}`);
});

test("readTicket handles auth failure, network failure, nonzero exit with valid JSON, and nonzero exit with invalid JSON", () => {
  const validJson = JSON.stringify(issue("Acceptance Criteria:\nKeep date", "Keep date"));

  // 1. Auth failure: distinct warning with exit code + redacted stderr; never treats stdout as success
  const authFailed = readTicket(key, jira, null, {
    workspace: trustedRoot,
    run: () => {
      throw Object.assign(new Error("Command failed."), {
        code: "ACLI_AUTH",
        exitCode: 1,
        detail: "✗ Error: unauthorized: use 'acli jira auth login' to authenticate",
        stdout: validJson,
      });
    },
  });
  expect(authFailed.failed).toBe(true);
  expect(authFailed.summary).toContain("authorization failed: exit 1");
  expect(authFailed.summary).toContain("unauthorized");

  // 2. Network failure: distinct warning with exit code + redacted stderr
  const netFailed = readTicket(key, jira, null, {
    workspace: trustedRoot,
    run: () => {
      throw Object.assign(new Error("Command failed."), {
        code: "ACLI_NETWORK",
        exitCode: 1,
        detail: "dial tcp: lookup [redacted]: no such host",
      });
    },
  });
  expect(netFailed.failed).toBe(true);
  expect(netFailed.summary).toContain("network failure: exit 1, dial tcp: lookup [redacted]: no such host");

  // 3. Nonzero exit with complete valid issue JSON + acli JSON-output error -> succeeds
  const recovered = readTicket(key, jira, null, {
    workspace: trustedRoot,
    run: () => {
      throw Object.assign(new Error("Command failed."), {
        code: "ACLI_OUTPUT",
        exitCode: 1,
        detail: "✗ Error: failed to output command result in JSON format",
        stdout: validJson,
      });
    },
  });
  expect(recovered.failed).toBe(false);
  expect(recovered.key).toBe(key);
  expect(recovered.summary).toBe("Orders");
  expect(recovered.claims[0]).toMatchObject({ status: "Approved", expected: "Keep date" });

  // 4. Nonzero exit with invalid or incomplete JSON -> fails with json output error (not authorization failed)
  for (const badStdout of ["{truncated", JSON.stringify({ errorMessages: ["Issue does not exist"] }), ""]) {
    const failedOut = readTicket(key, jira, null, {
      workspace: trustedRoot,
      run: () => {
        throw Object.assign(new Error("Command failed."), {
          code: "ACLI_OUTPUT",
          exitCode: 1,
          detail: "✗ Error: failed to output command result in JSON format",
          stdout: badStdout,
        });
      },
    });
    expect(failedOut.failed).toBe(true);
    expect(failedOut.summary).toContain(
      "json output error: exit 1, ✗ Error: failed to output command result in JSON format",
    );
    expect(failedOut.summary).not.toContain("authorization failed");
  }
});

import { ticketSnapshot } from "../src/surface/report/index.ts";

test("description grants verify independent complete lines even when unrelated comments are incomplete", () => {
  const criteria = ["Límite: cinco", "Guardar\nsin salir"];
  const description = criteria.join("\n");
  const read = (value: string) =>
    readTicket(key, { ...jira, trusted_criteria: ["description"] }, null, {
      workspace: trustedRoot,
      run: () => JSON.stringify(issue(value, "", { comment: { comments: [], total: 1 } })),
    });
  expect(live(description).claims).toEqual([]);
  const ticket = read(description);
  expect(ticket.partial).toBe(true);
  const fresh = ticketSnapshot([...criteria, "cinco", "diez"], ticket).snapshot;
  expect(fresh.claims.map((c) => c.expected)).toEqual(criteria);
  expect(fresh.claims[0]?.source).toMatch(/description [a-f0-9]{16}$/);
  const changed = ticketSnapshot(criteria, read("Límite: diez\nGuardar\nsin salir")).snapshot;
  expect(changed.claims.map((c) => c.expected)).toEqual([criteria[1]]);
  expect(changed.claims[0]?.source).not.toBe(fresh.claims[1]?.source);
});
