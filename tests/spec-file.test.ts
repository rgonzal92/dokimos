import {
  chmodSync,
  existsSync,
  linkSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { expect, onTestFinished, test } from "vitest";
import { writeSpec } from "../src/surface/spec-file.ts";

function workspace() {
  const dir = mkdtempSync(join(tmpdir(), "dokimos-spec-"));
  onTestFinished(() => rmSync(dir, { recursive: true, force: true }));
  mkdirSync(join(dir, ".dokimos"), { mode: 0o700 });
  return dir;
}

test("a second export cannot replace a private draft without permission", () => {
  const dir = workspace();
  const file = writeSpec(dir, "run-1", "first", {});
  expect(file).toBe(join(dir, ".dokimos/exports/run-1.spec.ts"));
  expect(statSync(file).mode & 0o777).toBe(0o600);
  expect(statSync(join(dir, ".dokimos/exports")).mode & 0o777).toBe(0o700);
  expect(() => writeSpec(dir, "run-1", "next", {})).toThrow(/--overwrite/);
  expect(readFileSync(file, "utf8")).toBe("first");
});

function configured() {
  const dir = workspace();
  mkdirSync(join(dir, "specs"));
  writeFileSync(
    join(dir, ".dokimos/config.toml"),
    '[app]\nbase_url="https://example.test"\n[[repos]]\nid="qa"\nrole="tests"\nroot="specs"\n',
    { mode: 0o600 },
  );
  return dir;
}

test("writable settings cannot authorize repository writes or prevent private exports", () => {
  const dir = configured();
  chmodSync(join(dir, ".dokimos/config.toml"), 0o666);
  const out = "specs/order.spec.ts";
  expect(() => writeSpec(dir, "R1", "test", { out })).toThrow(/settings/i);
  expect(existsSync(join(dir, out))).toBe(false);
  const file = writeSpec(dir, "R1", "draft", { out: ".dokimos/exports/order.spec.ts" });
  expect(readFileSync(file, "utf8")).toBe("draft");
});

test("a linked exports folder cannot redirect a default draft into source", () => {
  const dir = configured();
  symlinkSync(join(dir, "specs"), join(dir, ".dokimos/exports"));
  expect(() => writeSpec(dir, "R1", "test", {})).toThrow();
  expect(existsSync(join(dir, "specs/R1.spec.ts"))).toBe(false);
});

test("a repository test stays intact unless its replacement is explicit", () => {
  const dir = configured();
  const out = "specs/orders.spec.ts";
  const path = join(dir, out);
  writeFileSync(path, "existing", { mode: 0o644 });
  expect(() => writeSpec(dir, "R1", "first", { out })).toThrow(/--overwrite/);
  expect(readFileSync(path, "utf8")).toBe("existing");
  expect(writeSpec(dir, "R1", "next", { out: path, overwrite: true })).toBe(path);
  expect(readFileSync(path, "utf8")).toBe("next");
  expect(statSync(path).mode & 0o777).toBe(0o600);
});

test.each(["symlink", "hard link", "folder", "linked folder", "dangling link"])(
  "even an explicit overwrite refuses a %s",
  (kind) => {
    const dir = configured();
    const saved = join(dir, "saved.spec.ts");
    writeFileSync(saved, "original");
    let out = join(dir, "specs/order.spec.ts");
    if (kind === "symlink") symlinkSync(saved, out);
    if (kind === "hard link") linkSync(saved, out);
    if (kind === "folder") mkdirSync(out);
    if (kind === "dangling link") symlinkSync(join(dir, "missing"), out);
    if (kind === "linked folder") {
      symlinkSync(dir, join(dir, "specs/alias"));
      out = "specs/alias/saved.spec.ts";
    }
    expect(() => writeSpec(dir, "R2", "test", { out, overwrite: true })).toThrow();
    expect(readFileSync(saved, "utf8")).toBe("original");
  },
);

test.each([
  "specs/.env.spec.ts",
  "specs/.git/config.spec.ts",
  "specs/../specs/reentered.spec.ts",
  "specs-other/prefix.spec.ts",
  "specs/orders.ts",
  "specs/orders.spec.ts/",
  ".dokimos/exports/.hidden.spec.ts",
  "specs/bad\nname.spec.ts",
])("a draft cannot target %j", (out) => {
  const dir = configured();
  mkdirSync(join(dir, "specs/.git"));
  mkdirSync(join(dir, "specs-other"));
  expect(() => writeSpec(dir, "R3", "next", { out, overwrite: true })).toThrow();
});
