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
export const observedPrefix = ":observed:";
