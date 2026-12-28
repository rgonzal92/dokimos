import { mkdirSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import { blake3 } from "@noble/hashes/blake3.js";
import { syncMap } from "../src/codemap/sync.ts";
import { loadConfig } from "../src/core/config.ts";
import { personalStorage } from "../src/core/files.ts";
import { declarations, publishDeclarations } from "../src/store/codemap/lookup-grants.ts";
import { connectLedger } from "../src/store/db.ts";

export function reviewGeneral(
  workspace: string,
  target: "Render" | "Interact" | "Persist" | "Withhold",
  { app = "https://app.test", browser = "", route = "/items" } = {},
) {
  if (!homedir().startsWith(`${tmpdir()}/`)) throw new Error("Use only the test home.");
  const dir = join(workspace, ".dokimos");
  mkdirSync(dir, { mode: 0o700, recursive: true });
  const path = join(dir, "config.toml");
  writeFileSync(
    path,
    `[app]
base_url="${app}"
revision="abc"
[browser]
${browser}
[[repos]]
id="web"
root="${workspace}"
role="frontend"
[[knowledge]]
id="approved"
repo="web"
file="rule.json"
purpose="requirement"
revision=1`,
    { mode: 0o600 },
  );
  const general = { application: app, role: "Viewer", build: "abc", prerequisites: ["Ready"] };
  const text = "Review the current page.";
  const fact = {
    subject: "Page",
    relation: "requires",
    target,
    scope: "Site",
    reason: "Reviewed",
    source: "policy.md",
    line: 1,
    digest: Buffer.from(blake3(Buffer.from(text))).toString("hex"),
    role: general.role,
    build: general.build,
    general: { application: app, include: [route], exclude: [], prerequisites: general.prerequisites },
  };
  writeFileSync(join(workspace, "routes.tsx"), `const routes=[{path:"${route}",Component:Items}]`);
  writeFileSync(join(workspace, "policy.md"), text);
  writeFileSync(join(workspace, "rule.json"), JSON.stringify(fact), { mode: 0o600 });
  const config = loadConfig(path);
  const item = declarations(workspace, config).entries[0];
  if (!item) throw new Error("Invalid QA fixture.");
  writeFileSync(join(personalStorage(true), "knowledge.allow"), item.grant, { mode: 0o600 });
  const db = connectLedger(join(dir, "ledger.db"));
  try {
    publishDeclarations(db, [item.row]);
  } finally {
    db.close();
  }
  syncMap(join(dir, "map.db"), config.repos);
  return { source: item.grant, general };
}
