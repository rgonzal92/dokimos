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
