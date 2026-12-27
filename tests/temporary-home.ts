import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterAll } from "vitest";

const home = mkdtempSync(join(tmpdir(), "dokimos-home-"));
process.env.HOME = home;
afterAll(() => rmSync(home, { recursive: true, force: true }));
