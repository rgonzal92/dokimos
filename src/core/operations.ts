export const operations = [
  "goto",
  "click",
  "fill",
  "select",
  "press",
  "wait",
  "eval",
  "field_state",
  "check",
  "scroll",
  "hover",
  "back",
  "reload",
] as const;
export const modes = ["find", "trace", "impact", "unresolved", "context"] as const;
export const dialogRule = /^(?:dismiss|accept|accept=(?=(?:\s*\S){3})[^\n]{3,300})$/;
export const observedPrefix = ":observed:";

export const snapshotId = /^s\d{1,13}$/;
export const interaction = (op: string) => ["click", "fill", "select", "press", "hover"].includes(op);
