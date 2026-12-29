import type { loadConfig } from "../../core/config.ts";
import type { clock } from "../_timeout.ts";
import type { StepResult } from "../types.ts";
export class UiError extends Error {}
export class StaleError extends UiError {}
export type Config = ReturnType<typeof loadConfig>;
type Gesture = "waiting" | "start" | "end" | "withdrawn";
export type Options = {
  clock?: Partial<typeof clock>;
  settle: () => Promise<void>;
  check: () => Promise<void>;
  gesture?: (state: Gesture) => void;
  config: () => Config;
  expire?: (reason: string) => void;
};
export type StepObservation = {
  commit?: () => StepObservation;
  healed?: string;
  cache?: [number, string, string];
  field_state?: StepResult["field_state"];
  evaluation?: string;
  check_failed?: boolean;
  error?: string;
};
