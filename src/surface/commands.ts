import { mask } from "../core/sanitize.ts";
import { buildInfo } from "./_protocol.ts";
import { failure, isPreflight } from "./_setup.ts";
import type { Discovery } from "./plan-input.ts";

const help =
  "Dokimos · setup preflight --json [--jira] | init | doctor [--jira] | auth login [--no-verify] | auth status [--live] | browser release | map sync|unresolved | find | trace | impact | context | knowledge record | ticket | plans | report | finding | export spec ID [--case ID] [--out PATH] [--overwrite] | pdf-check | debrief-check | mcp";
function valid(ok: unknown): asserts ok {
  if (!ok) throw new Error(help);
}
async function input() {
  const chunks: Buffer[] = [];
  let bytes = 0;
  for await (const chunk of process.stdin) {
    bytes += chunk.length;
    if (bytes > 1048576) throw new Error("Shorten the redacted input.");
    chunks.push(chunk);
  }
  return new TextDecoder("utf8", { fatal: true }).decode(Buffer.concat(chunks));
}
async function browser(cmd: string, args: string[]) {
  const [action, flag] = args;
  valid(action === "status" || action === "login" || action === "release");
  valid(
    args.length <= 2 &&
      (cmd === "browser" ? action === "release" : action === "login" || action === "status"),
  );
  valid(
    !flag || (action === "login" && flag === "--no-verify") || (action === "status" && flag === "--live"),
  );
  const { control } = await import("../browser/hosts/index.ts");
  const result = await control(action, process.cwd(), {
    notice: console.error,
    live: flag === "--live",
    verify: !flag,
  });
  if (!result.ok) process.exitCode = 1;
  return result.text;
}
async function workspace(cmd: string, args: string[], services: Discovery) {
  if (cmd === "setup") {
    valid(isPreflight([cmd, ...args]));
    return JSON.stringify((await import("./preflight.ts")).preflight(args[2] === "--jira"));
  }
  if (cmd === "init") {
    valid(!args.length);
    return (await import("./workspace.ts")).init();
  }
  if (cmd === "doctor") {
    valid(!args.length || (args.length === 1 && args[0] === "--jira"));
    return (await import("./workspace.ts")).doctor(!!args.length);
  }
  if (cmd === "auth" || cmd === "browser") return browser(cmd, args);
  if (cmd === "ticket") return (await import("./ticket.ts")).ticket(args, "");
  if (needsLedger(cmd, args)) (await import("../store/migrate.ts")).requireUpgrade(process.cwd());
  if (cmd === "plans" || cmd === "context") return (await import("./plans.ts")).plans(cmd, args, services);
  if (cmd === "report" || cmd === "finding") {
    const commands = await import("./report/index.ts");
    return commands[cmd](args, args.includes("-") ? await input() : "");
  }
  return (await import("./map-cli.ts")).mapping(cmd, args);
}
async function dispatch([cmd, ...args]: string[], services: Discovery) {
  if (!cmd || ["--help", "-h"].includes(cmd) || args.includes("--help")) return help;
  if (cmd === "--build" && !args.length) return buildInfo();
  if (cmd === "mcp") {
    valid(!args.length);
    const { serve, Server } = await import("./mcp.ts");
    return serve(new Server(process.cwd()));
  }
  if (cmd === "export") return (await import("./spec.ts")).exportSpec(args);
  if (cmd === "pdf-check") return (await import("./pdf-check.ts")).pdfCheck(args);
  if (cmd === "debrief-check") {
    valid(!args.length);
    return (await import("./debrief.ts")).debrief(await input());
  }
  return workspace(cmd, args, services);
}
export async function main(args: string[], services: Discovery = {}) {
  try {
    const text = await dispatch(args, services);
    if (text) console.log(text);
  } catch (e) {
    if (args.length === 3 && args.join(" ") === "map sync --json") {
      console.log(JSON.stringify({ status: "blocked" }));
      process.exitCode = 1;
      return;
    }
    if (args[0] === "pdf-check") {
      console.log(
        e instanceof Error &&
          /^(?:BLOCKED over-limit \(5 MiB\)|pages=\d+ BLOCKED(?: over-limit)?)$/.test(e.message)
          ? e.message
          : "BLOCKED",
      );
      process.exitCode = 1;
      return;
    }
    const msg = e instanceof Error && e.name === "Error" && !Object.hasOwn(e, "code") ? e.message : "";
    if (
      args[0] === "debrief-check" &&
      msg.split("\n").every((line) => /^Review line \d+ for private details\. Found [\w, ]+\.$/.test(line))
    ) {
      console.error(msg);
      process.exitCode = 1;
      return;
    }
    failure(
      args,
      msg && !/[\n\r]|\/(?:home|tmp|root)\//.test(msg)
        ? mask(msg).slice(0, 500)
        : "Check the arguments, .dokimos settings, storage and setup. Preserve any earlier records.",
    );
  }
}

function needsLedger(cmd: string, args: string[]) {
  if (cmd === "map") return args[0] === "sync";
  if (cmd === "plans") return args[0] !== "seed" && !args.includes("--inspect");
  return ["report", "finding"].includes(cmd);
}
