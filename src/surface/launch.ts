import { execFileSync } from "node:child_process";
import { realpathSync } from "node:fs";
import { isAbsolute, join } from "node:path";
import { pathToFileURL } from "node:url";
import { setup } from "../store/runtime.ts";
import { failure, isPreflight } from "./_setup.ts";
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
  const status = setup([data, project, ...(install ? args : ["--check"])]);
  const approval = isPreflight(args) && status.startsWith("APPROVAL_REQUIRED ");
  if (verify || install || approval) {
    for (const tool of status.startsWith("READY ") ? ["git"] : ["git", "npm"])
      execFileSync(tool, ["--version"], {
        cwd: join(import.meta.dirname, "../.."),
        timeout: 5000,
        stdio: "ignore",
      });
    console.log(
      approval ? JSON.stringify({ status: "approval_required", lock: status.split(" ")[1] }) : status,
    );
    return;
  }
  if (!status.startsWith("READY ")) throw new Error();
  const entry = join(data, status.slice(6), "src/surface/commands.ts");
  const { main }: typeof import("./commands.ts") = await import(pathToFileURL(entry).href);
  await main(args);
}
try {
  await launch(process.argv.slice(2));
} catch {
  failure(
    process.argv.slice(4),
    "Check Node.js 24, Git, npm, plugin storage and the approved lock. Run /dokimos:setup. Preserve any earlier workspace files.",
  );
}
