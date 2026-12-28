import { readSync, realpathSync } from "node:fs";
import { dirname } from "node:path";
import { setFlagsFromString } from "node:v8";
import type { Decision } from "./_policy.ts";
import { decide } from "./decide.ts";

// This process parses once. Compiling a second, optimized grammar delayed exit by 150 ms on Node 24.
setFlagsFromString("--no-wasm-dynamic-tiering --no-wasm-tier-up");

function pluginRoot() {
  const root = dirname(dirname(import.meta.filename));
  const entry = dirname(dirname(process.argv[1] ?? import.meta.filename));
  return realpathSync.native(entry) === root ? entry : root;
}

function input(): unknown {
  const decoder = new TextDecoder("utf8", { fatal: true });
  const buffer = Buffer.alloc(16_384);
  let text = "";
  for (let bytes = 0; bytes <= 2_097_152; ) {
    const length = readSync(0, buffer);
    if (!length) return JSON.parse(text + decoder.decode());
    text += decoder.decode(buffer.subarray(0, length), { stream: true });
    bytes += length;
  }
  throw new Error("Input too large.");
}

async function check(): Promise<Decision | undefined> {
  try {
    return await decide(input(), pluginRoot());
  } catch {
    return ["deny", "Guard unavailable. Verify the plugin files and Node.js 24 or newer."];
  }
}

const answer = await check();
if (answer) {
  const [permissionDecision, permissionDecisionReason, updatedInput] = answer;
  const hookEventName = "PreToolUse";
  const hookSpecificOutput = { hookEventName, permissionDecision, permissionDecisionReason, updatedInput };
  console.log(JSON.stringify({ hookSpecificOutput }));
}
