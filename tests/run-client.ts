import { once } from "node:events";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { createServer, type RequestListener } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import * as v from "valibot";
import { onTestFinished } from "vitest";
import { Browser } from "../src/browser/hosts/index.ts";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage, trustWorkspace } from "../src/core/files.ts";
import { act } from "../src/core/models.ts";
import { connectLedger, connectMap } from "../src/store/db.ts";
import { pageWriter } from "../src/store/navigation.ts";
import { readRun, startRun } from "../src/store/report.ts";
import { browserPath } from "./browser-path.ts";
import { profileId } from "./browser-profile.ts";

export type Input = v.InferInput<typeof act>;
export const idOf = (text = "") => text.match(/snapshot=(s\d+)/)?.[1];
type Setup = {
  pages: string[];
  storedPages?: string[];
  settings?: string;
  application?: string;
  start?: Record<string, unknown>;
};
export async function recordedRun(
  answer: RequestListener,
  { pages, storedPages = pages, settings = "", application = "", start = {} }: Setup,
) {
  const hits: string[] = [];
  const app = createServer((req, res) => {
    if (req.url !== "/favicon.ico") hits.push(req.url ?? "");
    answer(req, res);
  });
  app.listen(0, "127.0.0.1");
  await once(app, "listening");
  const address = app.address();
  if (!address || typeof address === "string") throw new Error();
  const workspace = mkdtempSync(join(tmpdir(), "run-client-"));
  mkdirSync(join(workspace, ".dokimos"), { mode: 0o700 });
  const file = join(workspace, ".dokimos/config.toml");
  writeFileSync(
    file,
    `[policy]\nenvironment="isolated"\n[app]\nbase_url="http://127.0.0.1:${address.port}"\n${application}\n[browser]\nexecutable_path="${browserPath}"\n${settings}`,
    { mode: 0o600 },
  );
  trustWorkspace(workspace);
  const profile = profileId(loadConfig(file), workspace);
  mkdirSync(join(personalStorage(true), "profiles", profile), { recursive: true, mode: 0o700 });
  const map = connectMap(join(workspace, ".dokimos/map.db"));
  const writePage = pageWriter(map);
  for (const page of storedPages) writePage(page);
  map.close();
  const db = connectLedger(join(workspace, ".dokimos/ledger.db"));
  const item = { id: "C1", intent: "CHECK BEHAVIOR", criteria: ["Shown"], pages, prerequisites: [] };
  const opening = { kind: "start", command: "run", ticket: "", criteria: ["Shown"], pages };
  startRun(db, "trial", { ...opening, cases: [item], selected: ["C1"], ...start }, workspace);
  const client = new Browser(workspace);
  onTestFinished(async () => {
    await client.close();
    db.close();
    app.closeAllConnections();
    app.close();
    rmSync(workspace, { recursive: true, force: true });
  });
  const key = { case: "C1", attempt: 1 };
  const batch = (attempt = 1) => ({ ...key, attempt, kind: "batch", revision: "abc", record: "item1" });
  const decision = (attempt = 1, more = {}) => ({
    ...key,
    attempt,
    kind: "decision",
    rule: "Current",
    note: "Viewer verified",
    expected: "Shown",
    source: "User this run",
    authorized: true,
    verified: true,
    ...more,
  });
  const send = async (snapshot_id: string | undefined, steps: Input["steps"], plan: unknown, more = {}) => {
    const out = await client.execute(v.parse(act, { run_id: "trial", plan, snapshot_id, steps, ...more }));
    if (!out.result) throw new Error(out.error);
    return out.result;
  };
  const reset = async () => idOf((await client.execute({ reload_auth: true })).text);
  const kinds = () => readRun(db, "trial").map((e) => e.kind);
  return { client, db, workspace, hits, batch, decision, send, reset, kinds };
}
