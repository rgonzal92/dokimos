// Run in a dedicated Node process. Only the ticket command sees the synthetic runner.
import assert from "node:assert/strict";
import fs from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { trustWorkspace } from "../src/core/files.ts";

const site = "https://jira.example.test";
const jira = {
  project_key: "QA",
  acceptance_criteria_field: "customfield_10000",
  trusted_criteria_site: site,
  trusted_criteria: ["customfield_10000"],
  allow_attachment_metadata: true,
  strict_confirmation: false,
  ticket_timeout_seconds: 90,
  auth_timeout_seconds: 5,
};
const root = "QA-1";
const attachment = {
  id: "7",
  self: `${site}/rest/api/3/attachment/7`,
  filename: "a.png",
  mimeType: "image/png",
  size: 10,
};

const source = resolve(process.argv[2] ?? ".", "src/surface/ticket.ts");
type TicketCommand = typeof import("../src/surface/ticket.ts").ticket;

async function sample(ticket: TicketCommand, kind: string, workspace: string) {
  const metrics = { commands: 0, calls: 0, bytes: 0, elapsed: 0 };
  const calls: string[] = [];
  const edited = kind === "drift";
  function run(args: string[]) {
    const command = args.slice(2, 4).join(" ");
    calls.push(command);
    if (command === "comment list") return "[]";
    if (command === "attachment list") return JSON.stringify([attachment]);
    if (command === "view QA-2" && kind === "denial") throw Error("denied");
    if (command === "view QA-2") {
      return JSON.stringify({
        key: "QA-2",
        self: `${site}/rest/api/3/issue/QA-2`,
        fields: { summary: "Linked issue", description: "Linked detail" },
      });
    }
    const fields = {
      attachment: kind === "metadata" ? [attachment] : undefined,
      issuelinks: kind === "denial" || kind === "links" ? [{ outwardIssue: { key: "QA-2" } }] : undefined,
      description: edited
        ? (calls.length === 1 ? "first " : "edited ") +
          "a".repeat(7000) +
          (calls.length === 1 ? "old end" : "new end")
        : "Short description",
      comment:
        kind === "partial" ? { startAt: 1, total: 2, comments: [{ id: "2", body: "Last" }] } : undefined,
    };
    return JSON.stringify({ key: root, self: `${site}/rest/api/3/issue/${root}`, fields });
  }
  async function read(...args: string[]) {
    metrics.commands++;
    const before = performance.now();
    const out = await ticket(args, "", { workspace, jira, run });
    metrics.elapsed += performance.now() - before;
    metrics.bytes += Buffer.byteLength(out);
    return out;
  }
  if (kind === "invalid") {
    await assert.rejects(() => read("bad"));
  } else if (kind === "metadata") {
    assert.match(
      await read(root, "--attachment", "7", "--site", site, "--question", "Check?"),
      /attachment 7\./,
    );
  } else if (kind === "links") {
    assert.match(await read(root, "--links", "1"), /QA-2 \(hop 1\)/);
  } else if (kind === "denial") {
    assert.match(await read(root, "--links", "1"), /QA-2 unavailable/);
  } else if (kind === "drift") {
    const first = await read(root);
    const snap = /--page 2 --snapshot ([a-f0-9]{16})/.exec(first)?.[1];
    assert.ok(snap);
    await assert.rejects(() => read(root, "--page", "2", "--snapshot", snap), /changed between page reads/);
  } else {
    assert.match(await read(root), /Short description/);
  }
  metrics.calls = calls.length;
  return metrics;
}

const workspace = fs.mkdtempSync(join(tmpdir(), "jira-bench-"));
try {
  fs.mkdirSync(join(workspace, ".dokimos"), { mode: 0o700 });
  fs.writeFileSync(join(workspace, ".dokimos/config.toml"), '[app]\nbase_url="https://app.test"\n', {
    mode: 0o600,
  });
  trustWorkspace(workspace);
  const { ticket } = (await import(source)) as { ticket: TicketCommand };
  for (const kind of ["complete", "partial", "invalid", "drift", "links", "denial", "metadata"]) {
    const times: number[] = [];
    let last = { commands: 0, calls: 0, bytes: 0 };
    for (let i = 0; i < 5; i++) {
      const m = await sample(ticket, kind, workspace);
      times.push(Number(m.elapsed.toFixed(3)));
      last = m;
    }
    times.sort((a, b) => a - b);
    console.log(
      JSON.stringify({
        kind,
        commands: last.commands,
        calls: last.calls,
        bytes: last.bytes,
        ms: [times[2], times[4]],
      }),
    );
  }
} finally {
  fs.rmSync(workspace, { recursive: true, force: true });
}
