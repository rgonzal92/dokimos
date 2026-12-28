import { hash } from "node:crypto";
import { existsSync } from "node:fs";
import { join } from "node:path";

const wasm: Record<string, string> = {
  "dist/tree-sitter-bash.wasm": "8292919c88a0f7d3fb31d0cd0253ca5a9531bc1ede82b0537f2c63dd8abe6a7a",
  "dist/web-tree-sitter.wasm": "b64cf74c14a04c90fd4fc8a343632fd25a29ef9d91ae0ada0fe3eaf80cdcd658",
};
const reviewed: Record<string, string[]> = {
  "src/browser/passive/NOTICE.md": ["github.com"],
  "dist/map/LICENSES.txt": ["paulmillr.com"],
  "package-lock.json": [
    "github.com",
    "liberapay.com",
    "opencollective.com",
    "paulmillr.com",
    "registry.npmjs.org",
    "tidelift.com",
  ],
};
const secret =
  /-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:gh[pousr]_|github_pat_|sk-)[a-zA-Z0-9_-]{20,}|(?:bearer\s+|(?:password|api[_-]?key|secret|access_token)\s*[:=]\s*['"]?)[\w.+/-]{16,}/i;
const domains = /\b(?:[a-z0-9-]+\.)+(?:com|net|org|io|internal|corp|local|dev|cloud)\b(?!-)/g;
const hosts = /\b(?:https?|wss?):\/\/(?:[^/\s@]+@)?([a-z0-9.-]+)/g;
export function verifyPublic(name: string, bytes: Buffer) {
  const pin = wasm[name];
  if (pin) {
    if (hash("sha256", bytes) !== pin) throw Error(`Check the pinned WebAssembly file ${name}`);
    return [];
  }
  const text = new TextDecoder("utf8", { fatal: true }).decode(bytes);
  const problems = [];
  if (secret.test(text)) problems.push(`Possible credential in ${name}`);
  const allowed = new Set([
    "localhost",
    "127.0.0.1",
    "example.com",
    "example.net",
    "example.org",
    ...(reviewed[name] ?? []),
  ]);
  if (name === "scripts/public-files.ts")
    for (const host of Object.values(reviewed).flat()) allowed.add(host);
  const source = text.toLowerCase();
  for (const match of [...source.matchAll(hosts), ...source.matchAll(domains)]) {
    const host = match[1] ?? match[0];
    if (!allowed.has(host) && !/\.(?:test|example|invalid)$/.test(host)) {
      problems.push(`Review hostname in ${name}`);
      break;
    }
  }
  if (/^(?:GLOSSARY\.md|CODING_STANDARDS\.md|docs\/adr\/.*\.md)$/.test(name)) {
    for (const [, cited] of text.matchAll(/`([^`\s]+)`/g)) {
      if (!cited?.includes("/") || /^(?:\/|~|\$|\.dokimos)/.test(cited)) continue;
      if (!existsSync(cited) && !existsSync(join("src", cited)))
        problems.push(`${name} cites a missing path ${cited}`);
    }
  }
  return problems;
}
