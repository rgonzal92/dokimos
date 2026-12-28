import { inspect } from "./_inspect.ts";
import { approval, PathLimit, Paths, tooLong } from "./_paths.ts";
import { type Decision, humanOnly, jira, record } from "./_policy.ts";
import { shell } from "./_shell.ts";

const dokimos = /^mcp__plugin_dokimos_dokimos__(?:map_query|browser_act|browser_snapshot|browser_reset)$/;
export async function decide(
  event: unknown,
  pluginRoot = process.cwd(),
  cwd = process.cwd(),
): Promise<Decision | undefined> {
  if (!record(event) || typeof event.tool_name !== "string") return;
  const tool = event.tool_name;
  if (
    /^mcp__.*(?:jira|atlassian)/i.test(tool) &&
    !/^(get|search|list)(?:_|[A-Z]|$)/.test(tool.split("__").at(-1) ?? "")
  )
    return jira;
  if (tool === "Bash" && record(event.tool_input)) {
    const { command, timeout } = event.tool_input;
    const answer = await shell(command, pluginRoot, cwd);
    if (answer?.[2] && typeof timeout === "number") answer[2].timeout = timeout;
    return answer;
  }
  if (dokimos.test(tool)) return ["allow", "Dokimos MCP tool."];
  if (record(event.tool_input)) return file(tool, event.tool_input, cwd, pluginRoot);
}

function file(tool: string, args: Record<string, unknown>, cwd: string, root: string): Decision | undefined {
  const edit = ["Edit", "Write", "MultiEdit", "NotebookEdit"].includes(tool);
  const search = tool === "Grep" || tool === "Glob";
  if (!edit && !search && tool !== "Read") return;
  if (
    search &&
    [args.glob, args.pattern].some((value) => typeof value === "string" && value.includes("console-raw"))
  )
    return humanOnly;
  const raw = search ? args.path : (args.file_path ?? args.notebook_path);
  if (typeof raw !== "string" || !raw) return;
  try {
    const path = new Paths().spellings(cwd, raw);
    if (path.includes("console-raw") || (search && /\/\.dokimos\/runs(?:\/|$)/m.test(path))) return humanOnly;
    if (edit) return approval(path);
    if (inspect(raw, root, cwd, tool, args))
      return ["allow", "Dokimos plugin or configured source inspection."];
  } catch (error) {
    if (edit && error instanceof PathLimit) return tooLong;
  }
}
