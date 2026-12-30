export const help =
  "Dokimos · scripts/dokimos DATA PROJECT and one of: setup preflight --json [--jira] | --request-install LOCK | init | trust | doctor [--jira] | auth login [--no-verify] | auth status [--live] | browser release | map sync|unresolved | find | trace | impact | context | fact list|save|invalidate | ticket | readback | records | run-tests <Node/API test file> | plans | report | finding | export spec ID [--case ID] [--out PATH] [--overwrite] | pdf-check [--page N] [--max-pages N] <absolute PDF> | debrief-check | mcp";
export function wantsHelp([cmd, ...args]: string[]) {
  return !cmd || ["--help", "-h"].includes(cmd) || args.includes("--help");
}
export function isInstallRequest(argv: string[]) {
  const end = argv.includes("--") ? argv.indexOf("--") : argv.length;
  return argv.slice(0, end).some((arg) => /^--request-install(?:=|$)/.test(arg));
}
export function isPreflight([cmd, action, format, flag, ...extra]: string[]) {
  return (
    cmd === "setup" &&
    action === "preflight" &&
    format === "--json" &&
    (flag === undefined || flag === "--jira") &&
    !extra.length
  );
}
export function failure(args: string[], hint: string) {
  if (isPreflight(args)) console.log(JSON.stringify({ status: "blocked", hint }));
  else console.error(hint);
  process.exitCode = 1;
}
