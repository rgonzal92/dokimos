import type { Response } from "playwright-core";
import type { loadConfig } from "../../core/config.ts";
import type { clock } from "../_timeout.ts";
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
  expectedHttp?: (response: Response) => boolean;
  expire?: (reason: string) => void;
};
export type StepObservation = {
  commit?: () => StepObservation;
  healed?: string;
  cache?: [number, string, string];
  evaluation?: string;
  check_failed?: boolean;
  error?: string;
};

export const moved = "Control changed. Take a fresh Snapshot.";
