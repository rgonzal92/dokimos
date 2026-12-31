import { sameAddress, unfilled } from "../endpoints.ts";
import { SHORT_REF } from "../models.ts";
import { isPrivate, mask, printable } from "../sanitize.ts";
import type { State } from "./_state.ts";
import { type Batch, type Decision, ensure } from "./_types.ts";

type Resume = NonNullable<Decision["resume"]>;
const safe = (text: string) =>
  printable(text) && mask(text) === text && !isPrivate(text) && !text.includes("@");
function privateAddress(path: string) {
  try {
    return !safe(decodeURIComponent(path));
  } catch {
    return true;
  }
}
export function validateResume({ resume, authorized }: Decision) {
  if (!resume) return;
  const { path, needs_record, steps } = resume;
  ensure(!authorized, "Save resume only on a held decision.");
  ensure(
    /^\/(?!\/)/.test(path) && !path.includes("..") && printable(path),
    "Start resume.path with one slash.",
  );
  const open = unfilled(path);
  ensure(
    open === needs_record,
    open
      ? "Nobody can open a pattern. Save the list page with a step that opens the record, or set needs_record."
      : "Use needs_record only with a pattern such as /orders/:id.",
  );
  ensure(
    !privateAddress(path),
    "This address holds a private record ID or email. Save the list page with a step that opens the record, or the pattern with needs_record.",
  );
  for (const { target, value } of steps)
    ensure(
      safe(target) && !SHORT_REF.test(target) && !/^s\d+(?::|$)/.test(target) && (!value || safe(value)),
      "Use lasting targets in resume.steps (role:, testid:, text:, css: or an Intent Locator).",
    );
}
export function pendingResume(s: State, b: Batch) {
  const turns = s.attempts.get(b.case) ?? [];
  const held = turns.findLastIndex((a) => a.decision.resume);
  const reopened = turns
    .slice(held + 1)
    .some((a) => a.proof.some((o) => o.began.ops[0] === "goto" && o.completed > 0));
  return held >= 0 && !reopened ? turns[held]?.decision.resume : undefined;
}
export function resumes({ path }: Resume, base: string, address = "") {
  const url = URL.parse(address);
  return url?.origin === new URL(base).origin && !unfilled(url.href) && sameAddress(path, url.href);
}
