import { execFileSync } from "node:child_process";
import { realpathSync } from "node:fs";
import { isAbsolute, join } from "node:path";
import { pathToFileURL } from "node:url";
import { badLocation, SetupError, setup, withHint } from "../store/runtime.ts";
import { failure, isInstallRequest, isPreflight, usage, wantsHelp } from "./_setup.ts";
import { Server, serve } from "./mcp.ts";

function checked(argv: string[]) {
  const [major] = process.versions.node.split(".");
  if (Number(major) < 24)
    throw new SetupError(
      `Dokimos needs Node.js 24 or newer and found ${major}. Update Node.js, then run /dokimos:setup.`,
    );
  if (isInstallRequest(argv))
    throw new SetupError(
      "Nothing was installed because the Guard (the approval hook) did not review this request. Run it alone, exactly as the setup guide shows. If that fails too, check that /hooks lists the Dokimos hook.",
    );
  const [data = "", project = "", ...args] = argv;
  withHint(badLocation, () => {
    if (!isAbsolute(data) || !isAbsolute(project) || realpathSync(project) !== project || project === "/")
      throw new Error("Unsafe project or data path");
    process.chdir(project);
  });
  return { args, project, data };
}
function checkTools(tools: string[]) {
  for (const tool of tools)
    withHint(`${tool} did not run. Install it or correct PATH, then run /dokimos:setup.`, () =>
      execFileSync(tool, ["--version"], {
        cwd: join(import.meta.dirname, "../.."),
        timeout: 5000,
        stdio: "ignore",
      }),
    );
}
function prepare({ args, data, project }: ReturnType<typeof checked>) {
  const verify = args[0] === "--check",
    install = args[0] === "--install";
  if ((verify && args.length > 1) || (install && args.length > 2))
    throw new SetupError("This command has extra arguments. Use --help to list the accepted forms.");
  const status = setup([data, project, ...(install ? args : ["--check"])]);
  const ready = status.startsWith("READY ");
  const approval = !ready && isPreflight(args);
  if (verify || install || approval) {
    checkTools(ready ? ["git"] : ["git", "npm"]);
    console.log(
      approval ? JSON.stringify({ status: "approval_required", lock: status.split(" ")[1] }) : status,
    );
    return;
  }
  if (!ready)
    throw new SetupError(
      "The packages for this Dokimos version are not installed. Run setup preflight --json, then follow /dokimos:setup to request the install.",
    );
  return join(data, status.slice(6), "src/surface/commands.ts");
}
async function launch(argv: string[]) {
  if (!isInstallRequest(argv) && wantsHelp(argv.slice(2))) {
    console.log(usage(argv[2]));
    return;
  }
  const target = checked(argv);
  if (target.args[0] === "mcp" && target.args.length === 1) {
    await serve(new Server(target.project, {}, target.data));
    return;
  }
  const entry = prepare(target);
  if (!entry) return;
  const { main }: typeof import("./commands.ts") = await import(pathToFileURL(entry).href);
  await main(target.args);
}
try {
  await launch(process.argv.slice(2));
} catch (error) {
  failure(
    process.argv.slice(4),
    error instanceof SetupError
      ? error.message
      : "Check Node.js 24, Git, npm, plugin storage and the approved lock. Run /dokimos:setup. Preserve any earlier workspace files.",
  );
}
