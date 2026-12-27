import { execFileSync } from "node:child_process";
import { lstatSync, readFileSync, realpathSync } from "node:fs";
import { resolve } from "node:path";
import ts from "typescript";
import levels from "./layers.json" with { type: "json" };

const branches = new Set([
  ts.SyntaxKind.IfStatement,
  ts.SyntaxKind.ForStatement,
  ts.SyntaxKind.ForOfStatement,
  ts.SyntaxKind.ForInStatement,
  ts.SyntaxKind.WhileStatement,
  ts.SyntaxKind.DoStatement,
  ts.SyntaxKind.CaseClause,
  ts.SyntaxKind.CatchClause,
  ts.SyntaxKind.ConditionalExpression,
]);

function issue(file: ts.SourceFile, node: ts.Node, message: string) {
  const line = file.getLineAndCharacterOfPosition(node.getStart(file)).line + 1;
  console.error(`${file.fileName}:${line} ${message}`);
  process.exitCode = 1;
}

function markLines(file: ts.SourceFile, node: ts.Node, lines: Set<number>) {
  const start = file.getLineAndCharacterOfPosition(node.getStart(file)).line;
  const end = file.getLineAndCharacterOfPosition(node.end).line;
  for (let line = start; line <= end; line++) lines.add(line);
}

function inspectFunction(file: ts.SourceFile, fn: ts.FunctionLikeDeclaration) {
  const lines = new Set<number>();
  let complexity = 1;
  function walk(node: ts.Node) {
    if (ts.isFunctionLike(node) || ts.isClassLike(node)) return;
    if (branches.has(node.kind)) complexity++;
    if (ts.isToken(node)) markLines(file, node, lines);
    else for (const child of node.getChildren(file)) walk(child);
  }
  if (fn.body) walk(fn.body);
  if (lines.size > 40) issue(file, fn, `${lines.size} code lines > 40`);
  if (complexity > 10) issue(file, fn, `${complexity} branches > 10`);
  if (fn.parameters.length > 6) issue(file, fn, "more than 6 parameters");
}

const sql =
  /^\s*(?:select\s+(?:.+?\s+from\b|[0-9*?'("]|(?:null|count|sqlite_version)\b)|begin(?:\s+(?:transaction|immediate|exclusive|deferred))?\s*;?$|(?:commit|rollback)(?:\s+transaction)?\s*;?$|pragma\b|with\s+(?:recursive\s+)?\w+\s+as\s*\(|(?:insert|replace)(?:\s+or\s+\w+)?\s+into\b|(?:create|alter|drop)\s+(?:virtual\s+)?(?:table|index|trigger|view)\b|delete\s+from\b|update\s+\S+\s+set\b)/is;
function inspectStorage(file: ts.SourceFile, node: ts.Node) {
  if (file.fileName.startsWith("src/store/")) return;
  if ((ts.isStringLiteralLike(node) || ts.isTemplateLiteralToken(node)) && sql.test(node.text))
    issue(file, node, "move SQL to src/store/");
  if (ts.isPropertyAccessExpression(node) && ["prepare", "pragma", "loadExtension"].includes(node.name.text))
    issue(file, node, "move database access to src/store/");
}

function measure(name: string, source: string, lint: boolean) {
  const file = ts.createSourceFile(name, source, ts.ScriptTarget.Latest, true);
  const lines = new Set<number>();
  function walk(node: ts.Node) {
    if (lint) {
      if (ts.isFunctionLike(node) && "body" in node) inspectFunction(file, node);
      inspectStorage(file, node);
    }
    if (ts.isToken(node) && node.kind !== ts.SyntaxKind.EndOfFileToken) markLines(file, node, lines);
    else for (const child of node.getChildren(file)) walk(child);
  }
  walk(file);
  if (lint && !Object.hasOwn(levels, name.split("/")[1] ?? "")) issue(file, file, "Unknown layer");
  if (lint && source.replace(/\n$/, "").split("\n").length > 500)
    issue(file, file, "module exceeds 500 lines");
  return lines.size;
}

function workingFiles() {
  const names = execFileSync(
    "git",
    ["ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "src"],
    { encoding: "utf8" },
  );
  const files: Record<string, string> = {};
  for (const path of names.split("\0").filter(Boolean)) {
    const stat = lstatSync(path, { throwIfNoEntry: false });
    if (!stat) continue;
    if (!stat.isFile() || realpathSync(path) !== resolve(path))
      throw new Error("Expected regular source files");
    if (/\.[cm]?tsx?$/.test(path)) files[path] = readFileSync(path, "utf8");
    else if (path.endsWith(".sql") && !path.startsWith("src/store/"))
      throw new Error("Move SQL to src/store/");
  }
  return files;
}
const countOnly = process.argv[2] === "--count";
const files: Record<string, string> =
  countOnly || process.argv[2] === "--inspect-files" ? JSON.parse(readFileSync(0, "utf8")) : workingFiles();
const total = Object.entries(files).reduce(
  (sum, [name, source]) => sum + measure(name, source, !countOnly),
  0,
);
if (countOnly) console.log(total);
else {
  const release = readFileSync(new URL("../tests/check_release.py", import.meta.url), "utf8");
  const cap = Number(/^LINE_LIMIT = ([_0-9]+)$/m.exec(release)?.[1]?.replaceAll("_", ""));
  if (!Number.isSafeInteger(cap)) throw new Error("Missing production line limit");
  console.log(`TypeScript lines ${total} / ${cap}`);
  if (total > cap) process.exitCode = 1;
}
