import { spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import { resolve } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { evaluateRun, record } from "../src/store/report.ts";
import { idOf, recordedRun } from "./run-client.ts";

test("a Python and vanilla JS app records a test verdict with no indexed routes", async ({ skip }) => {
  if (spawnSync("python3", ["--version"]).status !== 0) skip("Python 3 is needed for Stockroom");
  const fixture = resolve("tests/fixtures/stockroom/server.py.txt");
  const child = spawn("python3", [fixture, "0"], { stdio: ["ignore", "pipe", "ignore"] });
  onTestFinished(() => void child.kill());
  const [port] = await Promise.race([
    once(child.stdout, "data"),
    once(child, "exit").then(() => {
      throw new Error("Stockroom exited during startup");
    }),
  ]);
  const route = "/stock/north/items/ord_124";
  const run = await recordedRun(
    (req, res) => {
      void fetch(`http://127.0.0.1:${String(port).trim()}${req.url}`).then(
        async (response) =>
          res
            .writeHead(response.status, Object.fromEntries(response.headers))
            .end(Buffer.from(await response.arrayBuffer())),
        () => res.writeHead(502).end(),
      );
    },
    { pages: [route], storedPages: [], start: { command: "test", request: "Check the Stockroom item" } },
  );
  const opened = await run.send(
    await run.reset(),
    [{ op: "goto", target: route }],
    [run.decision(), run.batch()],
  );
  expect(opened.ok, opened.error ?? "").toBe(true);
  const checked = await run.send(
    idOf(opened.snapshot),
    [{ op: "check", target: "role:heading:Stockroom", value: "visible" }],
    run.batch(),
    { screenshot: true },
  );
  expect(checked.ok, checked.error ?? "").toBe(true);
  const result = evaluateRun(run.db, "trial", run.workspace);
  const observation = result.results[0]?.attempts[0]?.proof.at(-1);
  expect(observation).toMatchObject({ route, counts: { console: 0, page: 0, http: 0 } });
  record(
    run.db,
    "trial",
    {
      kind: "assessment",
      case: "C1",
      attempt: 1,
      batch: observation?.began.binding.batch,
      actual: "Stockroom heading is visible",
      conclusion: "match",
      decisive: true,
      relevance: "in_scope",
    },
    { workspace: run.workspace },
  );
  expect(evaluateRun(run.db, "trial", run.workspace).results[0]?.verdict).toBe("PASS");
}, 15000);
