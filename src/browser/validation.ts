import { qualify } from "../core/models.ts";
import type { Act, Outcome, StepResult } from "./types.ts";
import { validateAct as validate } from "./ui/index.ts";

export function validateAct(cmd: Act) {
  try {
    const qualified = qualify(cmd);
    validate(qualified);
    return qualified;
  } catch (error) {
    return error instanceof Error ? error.message : "Invalid browser action.";
  }
}
export function initial(): StepResult {
  return {
    ok: false,
    steps_completed: 0,
    current_url: "",
    matched_route: null,
    healed_locators: [],
    errors_observed: [],
    screenshot_path: null,
    auth_expired: false,
    error: null,
    eval_results: [],
    evidence: null,
    cache: [],
  };
}
export function refusal(error: string, expired = false): Outcome {
  return { text: "", error: "", result: { ...initial(), error, auth_expired: expired } };
}
