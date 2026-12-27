import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { blake3 } from "@noble/hashes/blake3.js";
import { expect, test } from "vitest";
import { syncMap } from "../src/codemap/sync.ts";
import { connectLedger, connectMap } from "../src/store/db.ts";

test("a ledger citation indexes the Markdown digest without storing the document or indexing unrelated notes", ({
  onTestFinished,
}) => {
  const root = mkdtempSync(join(tmpdir(), "sync-policy-"));
  onTestFinished(() => rmSync(root, { recursive: true, force: true }));
  const path = join(root, "map.db");
  const text = "A saved condition for the checkout.";
  writeFileSync(join(root, "criteria.md"), text);
  writeFileSync(join(root, "personal.md"), "unrelated");
  const digest = Buffer.from(blake3(Buffer.from(text))).toString("hex");
  const ledger = connectLedger(join(root, "ledger.db"));
  try {
    ledger
      .prepare("INSERT INTO evidence_declarations VALUES('C1','requirement','web','criteria.md',?,'{}')")
      .run(digest);
  } finally {
    ledger.close();
  }
  const run = () => syncMap(path, [{ id: "web", role: "frontend", root }]);
  const db = connectMap(path);
  try {
    const initial = run();
    const rows = () => db.prepare("SELECT rel_path,blake3_hash FROM indexed_files").all();
    expect(rows()).toEqual([{ rel_path: "criteria.md", blake3_hash: digest }]);
    expect(JSON.stringify(db.prepare("SELECT * FROM indexed_files").all())).not.toContain(text);
    writeFileSync(join(root, "criteria.md"), "updated");
    expect(run().generation).not.toBe(initial.generation);
    expect(rows()).not.toContainEqual({ rel_path: "criteria.md", blake3_hash: digest });
  } finally {
    db.close();
  }
});
