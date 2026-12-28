import { hash } from "node:crypto";
import {
  chmodSync,
  linkSync,
  mkdirSync,
  mkdtempSync,
  readdirSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { crc32, deflateSync } from "node:zlib";
import * as fc from "fast-check";
import { PNG } from "pngjs";
import { beforeEach, expect, test } from "vitest";
import { readPng } from "../src/core/png.ts";
import { compareTransition } from "../src/core/visual.ts";

const run = "signup",
  folder = ".dokimos/runs/signup",
  before = `${folder}/before.png`,
  after = `${folder}/after.png`;
let root: string;
beforeEach(() => {
  root = mkdtempSync(join(tmpdir(), "visual-"));
  mkdirSync(join(root, folder), { recursive: true, mode: 0o700 });
  return () => rmSync(root, { recursive: true, force: true });
});
function screenshot(path: string, width: number, height: number, black: number[] = []) {
  const image = new PNG({ width, height });
  image.data.fill(255);
  for (const i of black) image.data.writeUInt32BE(255, 4 * i);
  const bytes = PNG.sync.write(image);
  writeFileSync(join(root, path), bytes, { mode: 0o600 });
  return hash("sha256", bytes);
}
test("a transition saves highlighted changes confined to the run with exact original image digests", () => {
  const start = screenshot(before, 5, 4);
  const end = screenshot(after, 5, 4, [6, 18]);
  const result = compareTransition(root, run, before, after, () => 12345);
  if (!result.diff_path) throw Error("Comparison missing");
  expect(result.diff_path).toMatch(/^\.dokimos\/runs\/signup\/diff-12345-[a-f0-9]+\.png$/);
  const file = join(root, result.diff_path);
  const bytes = readPng(file);
  expect(statSync(file).mode & 0o777).toBe(0o600);
  expect(result).toMatchObject({
    before_sha256: start,
    after_sha256: end,
    diff_sha256: hash("sha256", bytes),
    changed_pixels: 2,
    total_pixels: 20,
    changed_bbox: { x: 1, y: 1, width: 3, height: 3 },
  });
  expect(PNG.sync.read(bytes).data.readUInt32BE(24)).toBe(0xff0000ff);
  expect(readdirSync(join(root, folder))).toHaveLength(3);
  expect(hash("sha256", readPng(join(root, before)))).toBe(start);
  expect(hash("sha256", readPng(join(root, after)))).toBe(end);
});

test("a resize records only the mismatch and never creates a diff", () => {
  screenshot(before, 6, 5);
  screenshot(after, 5, 6);
  expect(compareTransition(root, run, before, after)).toEqual({ dimension_mismatch: true });
  expect(readdirSync(join(root, folder)).sort()).toEqual(["after.png", "before.png"]);
});

test("a comparison never crosses run boundaries or admits a link, changed permissions or a damaged image", () => {
  screenshot(before, 2, 2);
  screenshot(after, 2, 2);
  const sibling = ".dokimos/runs/other";
  mkdirSync(join(root, sibling), { mode: 0o700 });
  screenshot(`${sibling}/other.png`, 2, 2);
  const compare = (value: string) => compareTransition(root, run, before, value);
  expect(() => compare(`${sibling}/other.png`)).toThrow();
  expect(() => compare(`${folder}/../other/other.png`)).toThrow();
  expect(() => compare(before)).toThrow();
  symlinkSync("after.png", join(root, folder, "alias.png"));
  expect(() => compare(`${folder}/alias.png`)).toThrow();
  symlinkSync(run, join(root, ".dokimos/runs/link"));
  expect(() =>
    compareTransition(root, "link", before.replace(run, "link"), after.replace(run, "link")),
  ).toThrow();
  chmodSync(join(root, after), 0o640);
  expect(() => compare(after)).toThrow();
  chmodSync(join(root, after), 0o600);
  writeFileSync(join(root, after), Buffer.of(1, 2));
  expect(() => compare(after)).toThrow();
  screenshot(after, 2, 2);
  linkSync(join(root, after), join(root, folder, "hard.png"));
  expect(() => compare(after)).toThrow();
  expect(readdirSync(join(root, folder)).filter((p) => p.startsWith("diff-"))).toEqual([]);
});

test("a narrow image with too many rows never reaches comparison", () => {
  screenshot(before, 1, 65537);
  screenshot(after, 1, 65537);
  expect(() => compareTransition(root, run, before, after)).toThrow(/comparison limit/);
});

function chunk(name: string, body: Buffer) {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(body.length);
  const content = Buffer.concat([Buffer.from(name), body]);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(crc32(content));
  return Buffer.concat([length, content, crc]);
}
test.each([
  [1, 5462],
  [16, 4097],
])("a %i-bit PNG must fit the combined RGBA comparison budget after unpacking", (depth, height) => {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(4096);
  header.writeUInt32BE(height, 4);
  header[8] = depth;
  const bytes = Buffer.concat([
    Buffer.from("89504e470d0a1a0a", "hex"),
    chunk("IHDR", header),
    chunk("IDAT", deflateSync(Buffer.alloc((512 * depth + 1) * height))),
    chunk("IEND", Buffer.alloc(0)),
  ]);
  for (const path of [before, after]) writeFileSync(join(root, path), bytes, { mode: 0o600 });
  expect(readPng(join(root, after))).toEqual(bytes);
  expect(() => compareTransition(root, run, before, after)).toThrow(/comparison limit/);
  expect(readdirSync(join(root, folder))).toHaveLength(2);
});

test("a single changed pixel always has a one-pixel box, and matching screenshots never claim a change", () => {
  const size = fc.integer({ min: 1, max: 15 });
  fc.assert(
    fc.property(size, size, fc.nat(), (width, height, offset) => {
      const index = offset % (width * height);
      screenshot(before, width, height);
      screenshot(after, width, height);
      expect(compareTransition(root, run, before, after)).toMatchObject({
        changed_pixels: 0,
        changed_bbox: null,
      });
      screenshot(after, width, height, [index]);
      expect(compareTransition(root, run, before, after)).toMatchObject({
        changed_pixels: 1,
        changed_bbox: { x: index % width, y: Math.floor(index / width), width: 1, height: 1 },
      });
    }),
    { numRuns: 16, seed: 550 },
  );
});
