import { spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { once } from "node:events";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright-core";
import { parse } from "valibot";
import { expect, onTestFinished, test } from "vitest";
import { execute } from "../src/browser/recorded.ts";
import { LivePage } from "../src/browser/session.ts";
import { loadConfig } from "../src/core/config.ts";
import { trustWorkspace } from "../src/core/files.ts";
import { act } from "../src/core/models.ts";
import { connectLedger, connectMap } from "../src/store/db.ts";
import { evaluateRun, readRun, record } from "../src/store/report.ts";
import { browserPath } from "./browser-path.ts";
import { discoveryCommand } from "./discovery-command.ts";

const apps = [
  [
    "Fleet",
    "Offline vehicles after acknowledgement",
    "Offline total unchanged",
    "Offline total unchanged",
    "PASS",
  ],
  ["Basket", "Quantity above five", "Rejected", "Accepted", "FAIL"],
  ["Transfers", "Viewer approval permission", "Denied", "Denied", "PASS"],
  ["Appointments", "Same clinic after seven days", "Unavailable", "Missing clinic access", "BLOCKED"],
  ["Permisos", "Solicitud de cinco días", "Requiere aprobación", "Requiere aprobación", "PASS"],
] as const;

async function openApp(name: string, objective: string, actual: string) {
  const path = name === "Basket" ? "/basket/item_Q7XZ" : `/detail/${randomUUID()}`;
  const detail =
    name === "Appointments"
      ? "<h2>Missing clinic access</h2>"
      : name === "Basket"
        ? '<button onclick="localStorage.qty=6;location.reload()">6 items</button><output id="status"></output><script>document.querySelector("output").textContent=localStorage.qty==6?"Accepted":"Pending"</script>'
        : `<p id="status">${actual}</p>`;
  const writes: string[] = [];
  const app = createServer((req, res) => {
    if (req.method !== "GET") writes.push(req.method ?? "");
    res.writeHead(200, { "content-type": "text/html; charset=utf-8" });
    res.end(
      req.url === "/"
        ? `<a href="/workspace">${name}</a>`
        : req.url === "/workspace"
          ? `<a href="${path}">${objective}</a>`
          : `<input data-private aria-label="Private sample" value="hidden-test-data"><h1>${objective}</h1>${detail}`,
    );
  });
  app.listen(0, "127.0.0.1");
  await once(app, "listening");
  const address = app.address();
  if (!address || typeof address === "string") throw Error();
  const root = mkdtempSync(join(tmpdir(), "objective-"));
  onTestFinished(() => {
    app.close();
    rmSync(root, { recursive: true, force: true });
  });
  expect(spawnSync("git", ["init", "-q"], { cwd: root }).status).toBe(0);
  const data = join(root, ".dokimos");
  mkdirSync(data, { mode: 0o700 });
  const file = join(data, "config.toml");
  writeFileSync(
    file,
    `[app]\nbase_url="http://127.0.0.1:${address.port}"\nrevision="abc"\n[policy]\nenvironment="isolated"\n`,
    { mode: 0o600 },
  );
  trustWorkspace(root);
  const cli = (...args: string[]) => {
    const r = discoveryCommand(root, args, {});
    expect(r.status, r.stderr).toBe(0);
    return r.stdout;
  };
  const map = connectMap(join(data, "map.db"));
  const browser = await chromium.launch({ executablePath: browserPath });
  let id = 0;
  const page = await browser.newPage();
  const live = new LivePage(page, loadConfig(file), map, () => ++id, root);
  onTestFinished(async () => {
    await live.close();
    await browser.close();
    map.close();
  });
  return { root, live, cli, writes, page };
}
async function discover(live: LivePage) {
  let out = await live.execute(parse(act, { steps: [{ op: "goto", target: "/" }], snapshot: true }));
  for (let i = 0; i < 2; i++) {
    const text = out.result?.snapshot ?? "";
    const target = text.match(/((?:f\d+)?e\d+) link /)?.[1];
    expect(target, JSON.stringify(out)).toBeDefined();
    out = await live.execute(
      parse(act, { snapshot_id: live.newest, steps: [{ op: "click", target }], snapshot: true }),
    );
  }
  expect(out.result?.ok, JSON.stringify(out)).toBe(true);
  expect(JSON.stringify(out)).not.toContain("hidden-test-data");
  const action = out.result?.snapshot?.match(/((?:f\d+)?e\d+) button .*6 items/)?.[1];
  if (action) {
    out = await live.execute(
      parse(act, { snapshot_id: live.newest, steps: [{ op: "click", target: action }], snapshot: true }),
    );
    expect(out.result?.ok, JSON.stringify(out)).toBe(true);
  }
  const route = out.result?.matched_route;
  if (!route) throw Error("Missing observed route");
  const record = new URL(out.result?.current_url ?? "").pathname.split("/").at(-1);
  return { route, record };
}

test.each(apps)(
  "%s starts with no routes or learned facts and records only the checkpoint",
  async (name, objective, expected, actual, verdict) => {
    const { root, live, cli, writes, page } = await openApp(name, objective, actual);
    const request = `${objective}: ${expected}`;
    expect(cli("context", "--request", request, "--seed", "trial")).toContain("REQ1");
    const { route, record: identity } = await discover(live);
    const source = "User request";
    const item = {
      id: "C1",
      source,
      expected: request,
      pages: [route],
      steps: objective,
      obligation_ids: ["REQ1"],
    };
    cli("plans", "save", "trial", "--record", JSON.stringify({ cases: [item], final: true }));
    cli("plans", "start", "trial", "--command", "test", "--run", "trial");
    const db = connectLedger(join(root, ".dokimos/ledger.db"));
    onTestFinished(() => {
      db.close();
    });
    expect(readRun(db, "trial").filter((e) => e.kind === "observation")).toHaveLength(0);
    if (await page.locator("#status").count()) {
      const observed = await page.locator("#status").innerText();
      expect(observed).toBe(actual);
      const key = { case: "C1", attempt: 1 };
      const plan = [
        {
          kind: "decision",
          ...key,
          rule: "Current",
          expected: request,
          note: objective,
          source,
          verified: true,
          authorized: true,
          conditions: name,
          checkpoint: request,
          revision: "abc",
        },
        { kind: "batch", ...key, revision: "abc", record: identity },
      ];
      const cmd = parse(act, {
        run_id: "trial",
        snapshot_id: live.newest,
        plan,
        screenshot: true,
        steps: [{ op: "check", target: "css:#status", value: `text=${expected}` }],
      });
      const out = await execute(live, cmd, root);
      expect(out.result?.batch, JSON.stringify(out)).toBeTruthy();
      const conclusion = out.result?.check_failed ? "contradiction" : "match";
      record(
        db,
        "trial",
        {
          kind: "assessment",
          ...key,
          batch: out.result?.batch,
          actual: observed,
          conclusion,
          decisive: true,
        },
        { workspace: root },
      );
    } else expect(await page.locator("h2").innerText()).toBe("Missing clinic access");
    expect(writes).toEqual([]);
    expect(evaluateRun(db, "trial", root).results[0]?.verdict).toBe(verdict);
  },
  30000,
);
