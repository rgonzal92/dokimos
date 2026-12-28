import { execFileSync } from "node:child_process";
import { realpathSync } from "node:fs";
import { isAbsolute, join } from "node:path";
import { pathToFileURL } from "node:url";
import { setup } from "../store/runtime.ts";
import { Server, serve } from "./mcp.ts";

function checked(argv: string[]) {
  const [data, project, ...args] = argv;
  if (
    !data ||
    !project ||
    !isAbsolute(data) ||
    !isAbsolute(project) ||
    realpathSync(project) !== project ||
    project === "/" ||
    !args.length
  )
    throw new Error();
  if (Number(process.versions.node.split(".")[0]) < 24) throw new Error();
  return { args, project, data };
}
async function launch(argv: string[]) {
  const { args, data, project } = checked(argv);
  process.chdir(project);
  if (args[0] === "mcp" && args.length === 1) {
    await serve(new Server(project, {}, data));
    return;
  }
  const verify = args[0] === "--check",
    install = args[0] === "--install";
  if ((verify && args.length !== 1) || (install && args.length !== 2)) throw new Error();
  if (verify || install)
    for (const tool of ["git", "npm"])
      execFileSync(tool, ["--version"], {
        cwd: join(import.meta.dirname, "../.."),
        timeout: 5000,
        stdio: "ignore",
      });
  const status = setup([data, project, ...(install ? args : ["--check"])]);
  if (!verify && status.startsWith("READY ")) {
    const src = join(data, status.slice(6), "src");
    const load = (name: string) => import(pathToFileURL(join(src, `${name}.ts`)).href);
    if (install) {
      const { migrate } = await load("store/migrate");
      migrate(project);
    } else {
      const { main }: typeof import("./commands.ts") = await load("surface/commands");
      await main(args);
      return;
    }
  }
  if (!verify && !install) throw new Error();
  console.log(status);
}
try {
  await launch(process.argv.slice(2));
} catch {
  console.error(
    "Check Node.js 24, Git, npm, plugin storage and the approved lock. Run /dokimos:setup. Preserve any earlier workspace files.",
  );
  process.exitCode = 1;
}
