import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { build } from "esbuild";

// Starting each read in a fresh process bounds the entire query, including startup.
// Compile our modules ahead of time. Native packages still load from the checked install.
const folder = "dist/map";
const result = await build({
  entryPoints: ["src/surface/map-report.ts", "src/store/_reader.ts"],
  bundle: true,
  external: ["better-sqlite3", "koffi"],
  platform: "node",
  target: "node24",
  format: "esm",
  outdir: folder,
  entryNames: "[name]",
  outExtension: { ".js": ".mjs" },
  minify: true,
  legalComments: "none",
  write: false,
});
function asset(path, contents) {
  if (process.argv.includes("--check")) {
    if (!readFileSync(path).equals(contents)) throw new Error(`${path} is stale. Run npm run build:readers.`);
  } else {
    mkdirSync(folder, { recursive: true });
    writeFileSync(path, contents);
  }
}

for (const { path, contents } of result.outputFiles) asset(path, contents);
const licenses = ["valibot/LICENSE.md", "@noble/hashes/LICENSE", "smol-toml/LICENSE"].map(
  (path) => `${path}\n\n${readFileSync(`node_modules/${path}`, "utf8").trimEnd()}\n`,
);
asset(`${folder}/LICENSES.txt`, Buffer.from(licenses.join("\n")));
