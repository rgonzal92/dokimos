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

export function usage(cmd?: string) {
  if (cmd === "plans" || cmd === "context")
    return `context --request "Title visible. Tax appears." --seed order
plans save order --record '{"request_parts":["Title visible.","Tax appears."],"cases":[{"id":"title","pages":["/cart"],"steps":"Read heading","source":"User","expected":"Title visible."},{"id":"tax","pages":["/cart"],"steps":"Inspect totals","source":"User","expected":"Tax appears."}],"final":true}'
plans start order --command test --run trial
Use --command run|test|bug-hunt and optional --cases ID ... or --batch-size N. Inspect with plans ID --inspect.`;
  if (cmd === "report")
    return `browser_act plan example for a selected case after checking identity, revision and authority
[{"kind":"decision","case":"title","attempt":1,"rule":"Current","note":"Checked session","expected":"Title visible.","source":"User","authorized":true,"verified":true},{"kind":"batch","case":"title","attempt":1,"revision":"r1","record":"cart"}]
Use a fresh snapshot and screenshot. Substitute the returned batch ID and actual evidence.
report trial --record '{"kind":"assessment","case":"title","attempt":1,"batch":"BATCH","actual":"Heading visible","conclusion":"match","decisive":true,"viewed":true}'
report trial --finish`;
  if (cmd === "run-tests") return "run-tests FILE [--allow-writes] · --runner node is deprecated. Omit it.";
  if (cmd === "records")
    return "records RUN · --cleanup is deprecated. Record deletion with a verified browser receipt.";
  if (cmd === "fact")
    return "fact list [--route PATH | --batch BATCH | --after FAILED_BATCH | --history]\nfact save --batch BATCH --summary TEXT [--after FAILED_BATCH]\nfact invalidate ID --batch NEW_BATCH --version SOURCE_REF";
  return help;
}
