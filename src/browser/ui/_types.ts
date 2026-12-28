import type { loadConfig } from "../../core/config.ts";
import type { StepResult } from "../types.ts";
export class UiError extends Error {}
export class StaleError extends UiError {}
export type Config = ReturnType<typeof loadConfig>;
export type Options = {
  settle: () => Promise<void>;
  check: () => Promise<void>;
  gesture?: (active: boolean) => void;
  config: () => Config;
  expire?: (reason: string) => void;
};
export type StepObservation = {
  healed?: string;
  cache?: [number, string, string];
  field_state?: StepResult["field_state"];
  evaluation?: string;
  check_failed?: boolean;
  error?: string;
};
