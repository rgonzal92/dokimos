import { hash, randomBytes } from "node:crypto";
import { closeSync, constants, fsyncSync, lstatSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import pixelmatch from "pixelmatch";
import { PNG } from "pngjs";
import { openAt } from "./linux.ts";
import { readPng } from "./png.ts";
import { privateDirectory } from "./private.ts";
import { identifier } from "./report/index.ts";

function highlight(image: PNG) {
  const { width, height, data } = image;
  let left = width,
    top = height,
    right = -1,
    bottom = -1;
  for (let i = 0; i < data.length; i += 4) {
    if (data[i] !== 255 || data[i + 1] !== 0 || data[i + 2] !== 0) continue;
    const x = (i / 4) % width,
      y = Math.floor(i / 4 / width);
    left = Math.min(left, x);
    top = Math.min(top, y);
    right = Math.max(right, x);
    bottom = Math.max(bottom, y);
  }
  return right < 0 ? null : { x: left, y: top, width: right - left + 1, height: bottom - top + 1 };
}
function publish(dir: string, name: string, bytes: Buffer) {
  const folder = privateDirectory(dir);
  const draft = `.${name}`;
  const fdPath = `/proc/self/fd/${folder}`;
  try {
    const file = openAt(folder, draft, constants.O_CREAT | constants.O_EXCL | constants.O_WRONLY);
    try {
      try {
        writeFileSync(file, bytes);
        fsyncSync(file);
      } finally {
        closeSync(file);
      }
      if (!readPng(join(dir, draft)).equals(bytes)) throw Error("The visual comparison changed.");
      const target = join(fdPath, name);
      if (lstatSync(target, { throwIfNoEntry: false })) throw Error("Duplicate comparison");
      renameSync(join(fdPath, draft), target);
    } catch (error) {
      unlinkSync(join(fdPath, draft));
      throw error;
    }
    fsyncSync(folder);
  } finally {
    closeSync(folder);
  }
}
export function runImage(run: string, path: string) {
  identifier(run);
  const prefix = `.dokimos/runs/${run}/`;
  return path.startsWith(prefix) && /^[-a-zA-Z0-9_][\w.-]*\.png$/.test(path.slice(prefix.length));
}
export function compareTransition(
  workspace: string,
  run: string,
  before: string,
  after: string,
  now = Date.now,
  expected?: { before: string; after: string | undefined },
) {
  if (!runImage(run, before) || !runImage(run, after) || before === after)
    throw Error("Use separate screenshots from this run.");
  const dir = `.dokimos/runs/${run}`;
  const a = readPng(join(workspace, before));
  const b = readPng(join(workspace, after));
  const before_sha256 = hash("sha256", a);
  const after_sha256 = hash("sha256", b);
  if (
    expected &&
    (before_sha256 !== expected.before || (expected.after !== undefined && after_sha256 !== expected.after))
  )
    throw Error("A screenshot changed.");
  if (!a.subarray(16, 24).equals(b.subarray(16, 24))) return { dimension_mismatch: true } as const;
  const width = a.readUInt32BE(16),
    height = a.readUInt32BE(20);
  const channels = a[24] === 16 || b[24] === 16 ? 16 : 12;
  if (height > 65536 || width * height * channels > 256 * 1024 * 1024)
    throw Error("Screenshot exceeds the visual comparison limit.");
  const first = PNG.sync.read(a),
    last = PNG.sync.read(b);
  const output = new PNG({ width, height });
  const changed_pixels = pixelmatch(first.data, last.data, output.data, width, height, { threshold: 0.1 });
  const bytes = PNG.sync.write(output);
  const name = `diff-${now()}-${randomBytes(12).toString("hex")}.png`;
  publish(join(workspace, dir), name, bytes);
  return {
    diff_path: join(dir, name),
    changed_pixels,
    total_pixels: width * height,
    changed_bbox: highlight(output),
    before_sha256,
    after_sha256,
    diff_sha256: hash("sha256", bytes),
  };
}
