import { hash } from "node:crypto";
import * as v from "valibot";
import type { Locator } from "./models.ts";
import { isPrivate, mask, printable, shown } from "./sanitize.ts";

const action = v.picklist(["goto", "click", "fill", "select", "press", "hover", "wait", "check"]);
export const journeyStep = v.strictObject({
  op: action,
  route: v.string(),
  intent: v.optional(v.string()),
  signature: v.optional(v.string()),
  value: v.optional(v.string()),
});
export type JourneyStep = v.InferOutput<typeof journeyStep>;

const privateField =
  /(?:^|[^a-z])(?:pin|otp|ssn|cvv|passcode|one.time|security.code|credit.card|authorization|access.code)(?:[^a-z]|$)|[*•●]{3}/i;
const privateRoute =
  /\/(?:auth|login|sign-?in|magic-?link|confirmation|reset|verify|invit(?:e|ation)|oauth2?|activate|recover(?:y)?)\/|#|\/\.(\/|$)/i;
const opaqueToken = /\/(?=[A-Za-z0-9]*[a-z])(?=[A-Za-z0-9]*[A-Z])(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{24,}(?:\/|$)/;
type Action = { op: string; value?: string | null };
function echo(steps: Action[], parts: (string | null)[]) {
  return steps.some(({ op, value }) => {
    if ((op !== "fill" && op !== "select") || !value?.trim()) return false;
    const text = value.trim().toLowerCase();
    return parts.some(
      (p) => p && (p.toLowerCase() === text || (text.length > 2 && p.toLowerCase().includes(text))),
    );
  });
}

export function safeLabel(s: string) {
  return (
    s.length <= 300 &&
    printable(s) &&
    mask(s) === s &&
    !isPrivate(s) &&
    !privateField.test(s) &&
    !/masked|withheld|redacted|@|:\/\/|[?&]\w+=/i.test(s)
  );
}

export function predicate(op: string, value: string) {
  if (op === "press")
    return /^(Tab|Enter|Space|Escape|Backspace|Delete|Home|End|Arrow(Left|Right|Up|Down))$/.test(value);
  if (value.startsWith("text=")) return safeLabel(value.slice(5));
  return /^(visible|hidden|enabled|disabled|checked|unchecked|pressed|expanded|editable|readonly|valid|invalid|retained|count=\d{1,9})$/.test(
    value,
  );
}

export function captureStep(
  step: Action,
  route: string | null,
  anchor?: Locator | null,
  steps: Action[] = [],
): JourneyStep | undefined {
  const { op, value } = step;
  if (
    !route ||
    !v.is(action, op) ||
    !/^\/(?!\/)/.test(route) ||
    shown(route) !== route ||
    privateRoute.test(route) ||
    opaqueToken.test(route) ||
    !safeLabel(route) ||
    echo(steps, [route])
  )
    return;
  if (op === "goto") return { op, route };
  if (!anchor || !safeLabel(anchor.intent)) return;
  const { intent, frame_chain, test_id, aria_role, aria_name, stable_selector } = anchor;
  if (
    echo(steps, [
      test_id,
      aria_name,
      stable_selector,
      frame_chain,
      intent,
      op === "check" ? (value?.slice(5) ?? null) : null,
    ])
  )
    return;
  const signature = hash(
    "sha256",
    JSON.stringify([route, intent, frame_chain, test_id, aria_role, aria_name, stable_selector]),
  );
  const current = { op, route, intent, signature };
  if (op !== "press" && op !== "check") return current;
  if (value && predicate(op, value)) return { ...current, value };
}
