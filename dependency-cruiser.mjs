import { readdirSync } from "node:fs";
import { dirname } from "node:path";

import levels from "./scripts/layers.json" with { type: "json" };

function forbid(name, from, to) {
  return { name, severity: "error", from, to };
}
const layers = Object.entries(levels).map(([name, level]) => {
  const allowed = Object.keys(levels).filter(
    (target) =>
      target === name ||
      (name === "core" && target === "version.ts") ||
      (levels[target] < level && target !== "hooks"),
  );
  return forbid(
    `layer-${name.replace(/\W/g, "-")}`,
    { path: `^src/${name}(?:/|$)` },
    { path: "^src/", pathNot: `^src/(${allowed.join("|")})(?:/|$)` },
  );
});
const owners = new Set(
  readdirSync("src", { recursive: true })
    .filter((path) => /(^|\/)_[^/]+$/.test(path))
    .map(dirname),
);
const privacy = Array.from(owners, (owner) => {
  const folder = owner === "." ? "src/" : `src/${owner}/`;
  return forbid(`private-${owner.replaceAll("/", "-")}`, { pathNot: `^${folder}` }, { path: `^${folder}_` });
});

export default {
  forbidden: [
    ...layers,
    ...privacy,
    forbid("no-cycles", {}, { circular: true }),
    forbid("resolved-imports", {}, { couldNotResolve: true }),
    forbid(
      "sqlite-in-store",
      { path: "^src/", pathNot: "^src/store/" },
      { path: "(^node:sqlite$|node_modules/(better-sqlite3|sqlite3)/)" },
    ),
    forbid(
      "playwright-in-browser",
      { path: "^src/", pathNot: "^src/browser/" },
      { path: "node_modules/(@playwright/|playwright(-core)?/)" },
    ),
  ],
  options: {
    tsPreCompilationDeps: true,
    tsConfig: { fileName: "tsconfig.json" },
    doNotFollow: { path: "node_modules" },
    enhancedResolveOptions: { exportsFields: ["exports"], conditionNames: ["import", "node", "default"] },
  },
};
