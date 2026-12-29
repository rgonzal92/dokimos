export type Decision = ["deny" | "ask" | "allow", string, { command: string; [field: string]: unknown }?];
export const jira: Decision = ["deny", "Dokimos only reads Jira. Changes are blocked."];

export function record(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export const humanOnly: Decision = [
  "deny",
  "Raw console logs stay human-only. Inspect console-raw.jsonl outside the agent.",
];
