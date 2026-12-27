import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { crc32, deflateSync } from "node:zlib";
import { afterEach, beforeEach, expect, test } from "vitest";
import { readPng } from "../src/core/png.ts";

const screenshot = Buffer.from(
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGJiYGAAAAAA///5C/FYAAAABklEQVQDAAAMAAMmccOwAAAAAElFTkSuQmCC",
  "base64",
);
let dir: string;
beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "dokimos-png-"));
});
afterEach(() => {
  rmSync(dir, { recursive: true });
});

function read(data: Buffer) {
  const path = join(dir, "proof.png");
  writeFileSync(path, data, { mode: 0o600 });
  return readPng(path);
}

test("Chromium screenshot bytes survive verification, damaged chunks do not", () => {
  expect(read(screenshot)).toEqual(screenshot);
  for (const data of [
    screenshot.subarray(0, 8),
    screenshot.subarray(0, -1),
    Buffer.concat([screenshot, Buffer.alloc(1)]),
    Buffer.concat([screenshot.subarray(0, 45), Buffer.of(56), screenshot.subarray(46)]),
    Buffer.concat([screenshot.subarray(0, 57), screenshot.subarray(-12)]),
  ])
    expect(() => read(data)).toThrow(/Invalid screenshot/);
});

function chunk(kind: string, bytes: Buffer) {
  const data = Buffer.alloc(12 + bytes.length);
  data.writeUInt32BE(bytes.length);
  data.write(kind, 4);
  bytes.copy(data, 8);
  data.writeUInt32BE(crc32(data.subarray(4, -4)), data.length - 4);
  return data;
}

function png(rows: Buffer, layout = [8, 2, 0, 0, 0], height = 1, trail = Buffer.alloc(0)) {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(1);
  header.writeUInt32BE(height, 4);
  header.set(layout, 8);
  const pixels = chunk("IDAT", Buffer.concat([deflateSync(rows), trail]));
  return Buffer.concat([screenshot.subarray(0, 8), chunk("IHDR", header), pixels, screenshot.subarray(-12)]);
}

test("only complete non-interlaced images with bounded rows and valid filters count", () => {
  for (const data of [
    png(Buffer.of(0, 0), [1, 0, 0, 0, 0]),
    png(Buffer.alloc(9), [16, 6, 0, 0, 0]),
    png(Buffer.of(4, 0, 1, 2)),
  ]) {
    expect(read(data)).toEqual(data);
  }
  for (const data of [
    png(Buffer.alloc(2)),
    png(Buffer.alloc(4), undefined, 2),
    png(Buffer.alloc(5)),
    png(Buffer.of(0, 0, 0, 0, 5, 0, 0, 0), undefined, 2),
    png(Buffer.alloc(4), undefined, 1, Buffer.of(0)),
    png(Buffer.alloc(4), undefined, 0x4000001),
    ...[
      [8, 1, 0, 0, 0],
      [8, 2, 1, 0, 0],
      [8, 2, 0, 0, 1],
      [4, 2, 0, 0, 0],
    ].map((layout) => png(Buffer.alloc(4), layout)),
  ])
    expect(() => read(data)).toThrow(/Invalid screenshot/);
});

test("accept metadata and a single complete RGB palette before consecutive pixel chunks", () => {
  const splice = (data: Buffer, offset: number, ...parts: Buffer[]) =>
    Buffer.concat([data.subarray(0, offset), ...parts, data.subarray(offset)]);
  const palette = (n: number) => chunk("PLTE", Buffer.alloc(n));
  const note = chunk("tEXt", Buffer.from("key\0value"));
  const valid = splice(screenshot, 33, palette(768), note);
  expect(read(valid)).toEqual(valid);
  for (const data of [
    ...[0, 1, 771].map((n) => splice(screenshot, 33, palette(n))),
    splice(png(Buffer.alloc(2), [8, 0, 0, 0, 0]), 33, palette(3)),
    splice(valid, 33, palette(3)),
    splice(screenshot, -12, palette(3)),
    splice(screenshot, 57, note),
    splice(screenshot, 33, chunk("ABCD", Buffer.alloc(0))),
    splice(screenshot, 33, screenshot.subarray(8, 33)),
    splice(screenshot, 33, ...Array<Buffer>(16384).fill(note)),
  ])
    expect(() => read(data)).toThrow(/Invalid screenshot/);
});
