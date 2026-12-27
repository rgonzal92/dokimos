import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { build } from "esbuild";

function asset(file, content) {
  const path = `dist/${file}`;
  if (process.argv.includes("--check")) {
    if (!readFileSync(path).equals(content))
      throw new Error(`${path} is stale. Run node scripts/build-guard.mjs.`);
  } else {
    mkdirSync("dist", { recursive: true });
    writeFileSync(path, content);
  }
}

const bundle = await build({
  entryPoints: ["src/hooks/guard.ts"],
  bundle: true,
  platform: "node",
  target: "node24",
  format: "esm",
  minify: true,
  write: false,
});
asset("guard.mjs", bundle.outputFiles[0].contents);

const grammar = import.meta.resolve("tree-sitter-bash/tree-sitter-bash.wasm");
const runtime = import.meta.resolve("web-tree-sitter/web-tree-sitter.wasm");
asset("tree-sitter-bash.wasm", readFileSync(new URL(grammar)));
asset("web-tree-sitter.wasm", readFileSync(new URL(runtime)));
const notices = ["tree-sitter-bash", "web-tree-sitter", "smol-toml"].map(
  (name) => `${name}\n\n${readFileSync(`node_modules/${name}/LICENSE`, "utf8").trimEnd()}\n`,
);
asset("guard-LICENSES.txt", Buffer.from(notices.join("\n")));
