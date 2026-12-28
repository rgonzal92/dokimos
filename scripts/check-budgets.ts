import { execFileSync } from "node:child_process";
import { lstatSync, readdirSync, readFileSync, realpathSync } from "node:fs";
import { resolve } from "node:path";
import ts from "typescript";
import { verifyPublic } from "./public-files.ts";
import { weak } from "./weak-tests.ts";

const COMMENT_LIMIT = 16;
const PATCH_LIMIT = 4;
const GUARD_LINE_LIMIT = 45;
const adrs = new Set(readdirSync("docs/adr").map((path) => path.slice(0, 4)));
function issue(text: string) {
  console.error(text);
  process.exitCode = 1;
}
function comments(file: ts.SourceFile) {
  const found = new Map<number, string>();
  const visit = (node: ts.Node) => {
    const ranges = [
      ...(ts.getLeadingCommentRanges(file.text, node.getFullStart()) ?? []),
      ...(ts.getTrailingCommentRanges(file.text, node.end) ?? []),
    ];
    for (const { pos, end } of ranges) found.set(pos, file.text.slice(pos, end));
    ts.forEachChild(node, visit);
  };
  visit(file);
  return found;
}

const excuse =
  /\b(?:workaround|hack|for now|temporar(?:y|ily)|quick fix|band-?aid|intentional(?:ly)?|on purpose|(?:don't|do not) (?:remove|change|touch))\b/i;
function lintComments(file: ts.SourceFile, tests: Set<string>) {
  let count = 0;
  for (const [pos, text] of comments(file)) {
    const at = `${file.fileName}:${file.getLineAndCharacterOfPosition(pos).line + 1}`;
    if (/(?:biome-ignore|@ts-(?:ignore|expect-error|nocheck))\b/.test(text)) {
      if (!/(?:biome-ignore\s+[^:]+:|@ts-(?:ignore|expect-error|nocheck)\s*[:-])\s+\S/.test(text))
        issue(`${at} suppression needs a reason`);
      continue;
    }
    if (!file.fileName.startsWith("src/")) continue;
    if (/\bshortcut:/.test(text)) continue;
    count++;
    if (excuse.test(text)) issue(`${at} excuses a shortcut`);
    if (
      /\b(?:never|always|must not|do not|don't)\b/i.test(text) &&
      !/\b(?:ADR-\d{4}|[\w-]+\.test\.ts)\b/.test(text)
    )
      issue(`${at} uncited rule`);
    for (const [id, adr] of text.matchAll(/\bADR-(\d{4})\b|\b[\w-]+\.test\.ts\b/g)) {
      if (adr ? !adrs.has(adr) : !tests.has(id)) issue(`${at} missing ${id}`);
    }
  }
  return count;
}

function checkLimit(name: string, value: number, limit: number) {
  if (value > limit) issue(`${name} exceeded (${value} > ${limit})`);
  if (value < limit) issue(`Lower ${name} to ${value}`);
}
function check(files: Record<string, string>, all: boolean) {
  let comments = 0,
    patches = 0;
  const tests = new Set(readdirSync("tests"));
  for (const path of Object.keys(files)) if (path.startsWith("tests/")) tests.add(path.slice(6));
  for (const [name, text] of Object.entries(files)) {
    if (!all) for (const problem of verifyPublic(name, Buffer.from(text))) issue(problem);
    if (!/^(?:src|tests)\/.*\.[cm]?tsx?$/.test(name)) continue;
    const file = ts.createSourceFile(name, text, ts.ScriptTarget.Latest, true);
    comments += lintComments(file, tests);
    if (name === "src/hooks/guard.ts" && text.trimEnd().split("\n").length > GUARD_LINE_LIMIT)
      issue("Guard line budget exceeded");
    if (/^tests\/.*\.(test|spec)\.ts$/.test(name)) {
      for (const problem of weak(file)) issue(problem);
      patches += [...text.matchAll(/\bvi\.(?:mock|doMock|spyOn|stubGlobal|stubEnv)\s*\(/g)].length;
    }
  }
  if (all) {
    checkLimit("COMMENT_LIMIT", comments, COMMENT_LIMIT);
    checkLimit("PATCH_LIMIT", patches, PATCH_LIMIT);
  }
}
function working() {
  const paths = execFileSync("git", ["ls-files", "-z", "--cached", "--others", "--exclude-standard"], {
    encoding: "utf8",
    timeout: 10000,
  })
    .split("\0")
    .filter(Boolean);
  const files: Record<string, string> = {};

  for (const path of paths) {
    const info = lstatSync(path, { throwIfNoEntry: false });
    if (!info) continue;
    if (
      path
        .split("/")
        .some((part) =>
          /^(?:\.env(?:\..+)?|\.dokimos|\.npmrc|\.git-credentials|cookies(?:\.\w+)?|credentials(?:\.\w+)?|.*\.(?:key|pem|p12|pfx))$/i.test(
            part,
          ),
        ) ||
      !info.isFile() ||
      realpathSync(path) !== resolve(path)
    ) {
      issue(`Check public file ${path}`);
      continue;
    }
    const data = readFileSync(path);
    for (const problem of verifyPublic(path, data)) issue(problem);
    if (/^(?:src|tests)\/.*\.[cm]?tsx?$/.test(path)) files[path] = data.toString();
  }
  return files;
}

if (process.argv[2] === "--inspect-files") check(JSON.parse(readFileSync(0, "utf8")), false);
else check(working(), true);
