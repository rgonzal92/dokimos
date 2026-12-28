import { createHash } from "node:crypto";
import { lstatSync, readFileSync, realpathSync } from "node:fs";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import csharp from "@ast-grep/lang-csharp";
import type { SgNode } from "@ast-grep/napi";

type Parser = typeof import("@ast-grep/napi");
let loaded: Parser | undefined;
const pins = new Map([
  [
    "linux-x64",
    {
      grammar: "02c2e104a464509ab9f7b139da110a8c26a77468c22f5137679e329260dc8a39",
      napi: "3777aacb4dd17b58685796fbb8ba4fc455b56fa179d24298783dca235759c0e7",
    },
  ],
  [
    "linux-arm64",
    {
      grammar: "ca4f1f7d28e2313f0614e9090dd59380209ed3c7ae7350f09d20b95763d9677c",
      napi: "28ad21670eaafcf7b7dcfa1de1fdb2e956f8a680bac26e3e03b22ba6a7fd5904",
    },
  ],
]);

function verified(path: string, digest: string) {
  const info = lstatSync(path, { throwIfNoEntry: false });
  return (
    info?.isFile() &&
    info.nlink === 1 &&
    info.size <= 12 * 1024 * 1024 &&
    realpathSync(path) === path &&
    createHash("sha256").update(readFileSync(path)).digest("hex") === digest
  );
}

function load(): Parser {
  const platform = `${process.platform}-${process.arch}`;
  const pin = pins.get(platform);
  const native = resolve(
    import.meta.dirname,
    "../../node_modules/@ast-grep",
    `napi-${platform}-gnu/ast-grep-napi.${platform}-gnu.node`,
  );
  if (!pin || !verified(native, pin.napi) || !verified(csharp.libraryPath, pin.grammar))
    throw new Error("Cannot verify the C# parser. Check the installed Dokimos release.");
  const parser: Parser = createRequire(import.meta.url)(native);
  parser.registerDynamicLanguage({ csharp });
  return parser;
}

export function parse(source: string, language: "csharp" | "TypeScript"): SgNode {
  loaded ??= load();
  return loaded.parse(language, source.replace(/^\uFEFF/, "")).root();
}
