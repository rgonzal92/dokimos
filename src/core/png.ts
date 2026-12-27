import { extname } from "node:path";
import { crc32, inflateSync } from "node:zlib";
import { readRegular } from "./files.ts";

const imageLimit = 64 * 1024 * 1024;
const expandedLimit = 256 * 1024 * 1024;
const signature = Buffer.from("89504e470d0a1a0a0000000d49484452", "hex");

function* chunks(data: Buffer) {
  if (!data.subarray(0, 16).equals(signature)) throw new Error();
  let offset = 8;
  for (let i = 0; i < 16_384; i++) {
    const size = data.readUInt32BE(offset);
    const kind = data.toString("latin1", offset + 4, offset + 8);
    const end = offset + 8 + size;
    if (end + 4 > data.length || (kind === "IHDR" && i !== 0)) throw new Error();
    if (crc32(data.subarray(offset + 4, end)) !== data.readUInt32BE(end)) throw new Error();
    if (kind === "IEND") {
      if (size || end + 4 !== data.length) throw new Error();
      return;
    }
    yield { kind, block: data.subarray(offset + 8, end) };
    offset = end + 4;
  }
  throw new Error();
}

function layout(data: Buffer) {
  const width = data.readUInt32BE(16),
    height = data.readUInt32BE(20);
  const depth = data.readUInt8(24),
    color = data.readUInt8(25);
  const channels = [1, 0, 3, 0, 2, 0, 4][color];
  if (!width || !height || !channels || data.readUIntBE(26, 3)) throw new Error();
  if (!(color === 0 ? [1, 2, 4, 8, 16] : [8, 16]).includes(depth)) throw new Error();
  const row = 1 + Math.ceil((width * channels * depth) / 8);
  const expected = row * height;
  if (expected > expandedLimit) throw new Error();
  return { row, expected };
}

function compressedPixels(data: Buffer) {
  const blocks: Buffer[] = [];
  let palette = data[25] === 2 || data[25] === 6;
  let previous = "";
  for (const { kind, block } of chunks(data)) {
    if (kind === "IDAT") {
      if (blocks.length && previous !== "IDAT") throw new Error();
      blocks.push(block);
    } else if (kind === "PLTE") {
      if (!palette || blocks.length || !block.length || block.length > 768 || block.length % 3)
        throw new Error();
      palette = false;
    } else if (kind !== "IHDR" && !/^[a-z][a-zA-Z]{3}$/.test(kind)) throw new Error();
    previous = kind;
  }
  return Buffer.concat(blocks);
}

function verify(data: Buffer) {
  const { row, expected } = layout(data);
  const compressed = compressedPixels(data);
  // Node's info option returns the engine, including the number of compressed bytes consumed.
  const { buffer, engine } = inflateSync(compressed, {
    info: true,
    maxOutputLength: expected,
  }) as unknown as {
    buffer: Buffer;
    engine: { bytesWritten: number };
  };
  if (buffer.length !== expected || engine.bytesWritten !== compressed.length) throw new Error();
  for (let offset = 0; offset < expected; offset += row) {
    if (buffer.readUInt8(offset) > 4) throw new Error();
  }
}

export function readPng(path: string, options: { private?: boolean; limit?: number } = {}) {
  if (extname(path) !== ".png") throw new Error("Invalid screenshot.");
  const data = readRegular(path, {
    private: options.private,
    limit: Math.min(options.limit ?? imageLimit, imageLimit),
  });
  try {
    verify(data);
    return data;
  } catch {
    throw new Error("Invalid screenshot.");
  }
}
