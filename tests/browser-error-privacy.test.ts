import { existsSync, readFileSync, statSync } from "node:fs";
import { join } from "node:path";
import { expect, test } from "vitest";
import { evaluateRun, readRun } from "../src/store/report.ts";
import { recordedRun } from "./run-client.ts";

const html = `<!doctype html><link rel=icon href="data:,">
<script>console.error('failed for violet@sparrow.example.test')</script>
<script>throw new TypeError('failed for violet@sparrow.example.test Bearer secret5379 retry')</script>
<script>throw Object.assign(new Error('connection denied at /home/orchid/app.ts'), {name:'OrchidOak'})</script>
<script>fetch('/graphql', { method: 'POST', body: JSON.stringify([
  {query: 'query Items { count }'}, {query: 'query Stock { available }'}
]) })</script>`;

const response = [
  {
    data: { count: null },
    errors: [
      { message: "failed for violet@sparrow.example.test" },
      { message: "denied for 4111-2222-3333-4444" },
    ],
  },
  {
    errors: [
      { message: "warning: network Bearer secret5379" },
      { message: "timeout at /home/marigold/api.ts" },
      { message: "startup" },
    ],
  },
];

test.each([false, true])(
  "a goto-only startup query stays separate in the journal with graphql_required=%s",
  async (graphql_required) => {
    const { db, workspace, reset, send, decision, batch } = await recordedRun(
      (req, res) => {
        if (req.url === "/graphql")
          res.writeHead(200, { "content-type": "application/json" }).end('{"data":{"total":3}}');
        else res.writeHead(200, { "content-type": "text/html" }).end('<script>fetch("/graphql")</script>');
      },
      { pages: ["/items"] },
    );
    const result = await send(
      await reset(),
      [{ op: "goto", target: "/items" }],
      [decision(), { ...batch(), graphql_required }],
    );
    const counts = { graphql_checked: 1, graphql_during_load: 1, graphql_incomplete: 0 };
    expect(result).toMatchObject({ ok: true, evidence: counts });
    expect(readRun(db, "trial").at(-1)).toMatchObject({ kind: "observation", counts });
    const { pending } = evaluateRun(db, "trial", workspace).review;
    expect([...pending]).toEqual(graphql_required ? [expect.stringMatching(/^graphql_incomplete in /)] : []);
  },
);

test.each([false, true])(
  "page and batched GraphQL errors keep only safe names and previews with keep_raw_console=%s",
  async (raw) => {
    const { db, workspace, reset, send, decision, batch } = await recordedRun(
      (req, res) => {
        if (req.url === "/graphql")
          res.writeHead(200, { "content-type": "application/json" }).end(JSON.stringify(response));
        else res.writeHead(200, { "content-type": "text/html" }).end(html);
      },
      { pages: ["/items"], settings: `keep_raw_console=${raw}` },
    );
    const result = await send(await reset(), [{ op: "goto", target: "/items" }], [decision(), batch()]);
    const saved = readRun(db, "trial");
    const counts = {
      console: 1,
      page: 2,
      graphql_checked: 1,
      graphql_during_load: 1,
      graphql_errors: 5,
      graphql_incomplete: 0,
    };
    expect(result).toMatchObject({ ok: true, evidence: counts });
    expect(saved.at(-1)).toMatchObject({
      kind: "observation",
      counts,
      raw_console: raw,
      diagnostics: [
        { kind: "console", message: "failed for [masked]" },
        { kind: "page", name: "TypeError", message: "failed for [masked] [masked] retry" },
        { kind: "page", name: "[withheld]", message: "connection denied at ~/app.ts" },
        {
          kind: "graphql",
          status: 200,
          reason: "errors",
          message:
            "failed for [masked] | denied for [masked] | warning: network [masked] | timeout at ~/api.ts",
        },
      ],
    });
    expect(JSON.stringify([result, saved])).not.toMatch(
      /violet@sparrow|secret5379|\/home\/orchid|\/home\/marigold|4111-2222-3333-4444|OrchidOak/i,
    );
    const log = join(workspace, ".dokimos/runs/trial/console-raw.jsonl");
    expect(existsSync(log)).toBe(raw);
    if (raw) {
      expect(statSync(log).mode & 0o777).toBe(0o600);
      expect(JSON.parse(readFileSync(log, "utf8"))).toMatchObject({
        kind: "console",
        text: "failed for violet@sparrow.example.test",
      });
    }
  },
);
