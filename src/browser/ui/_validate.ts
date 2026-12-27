import type { Locator } from "playwright-core";
import { SHORT_REF } from "../../core/models.ts";
import { isPrivate, mask } from "../../core/sanitize.ts";
import type { Act, Step } from "../types.ts";
import { ref } from "./_snapshot.ts";
import { UiError } from "./_types.ts";

type Role = Parameters<Locator["getByRole"]>[0];
export const roles =
  "alert alertdialog application article banner blockquote button caption cell checkbox code columnheader combobox complementary contentinfo definition deletion dialog directory document emphasis feed figure form generic grid gridcell group heading img insertion link list listbox listitem log main marquee math menu menubar menuitem menuitemcheckbox menuitemradio meter navigation none note option paragraph presentation progressbar radio radiogroup region row rowgroup rowheader scrollbar search searchbox separator slider spinbutton status strong subscript superscript switch tab table tablist tabpanel term textbox time timer toolbar tooltip tree treegrid treeitem".split(
    " ",
  );
export function named(value: string) {
  const [, role, name] = /^role:([^:]+):(.+)$/s.exec(value) ?? [];
  if (role && roles.includes(role) && name?.trim()) return { role: role as Role, name };
}
export const absent = (step: Step) => step.op === "check" && /^(hidden|count=0+)$/.test(step.value ?? "");
export function identity(value: string) {
  return value.length <= 300 && value === mask(value) && !isPrivate(value);
}
const css =
  /^(?:[.\w#* ,+~-]|>(?!>)|\[(?:data-[\w-]+|id|name|class|type|role|aria-label)(?:=[\w."'-]+)?\])+$/;
function validateSelector(target: string, checking: boolean) {
  const colon = target.indexOf(":");
  const type = target.slice(0, colon),
    value = target.slice(colon + 1);
  if (!value.trim() || !["text", "testid", "role", "css"].includes(type))
    throw new UiError("Use an explicit role, text, testid or simple CSS selector.");
  if (type === "role" && !named(target)) throw new UiError("Use a role with its accessible name.");
  const malformed = !/['"\\:]/.test(value) && /(?:^|,)\s*,|[.#](?![\w-])|\[[^\][\n]*$/.test(value);
  if (type === "css" && (malformed || /[[,(>]$/.test(value.trimEnd()) || (checking && !css.test(value))))
    throw new UiError("Use a fresh Snapshot Ref or simple CSS.");
  if (checking && ["text", "role"].includes(type) && mask(target) !== target)
    throw new UiError("Use a non-sensitive selector.");
}
function check(step: Step) {
  if (step.save_as != null) throw new UiError("Omit save_as for a UI check.");
  const value = step.value ?? "";
  if (value.startsWith("text=")) {
    const expected = value.slice(5).trim();
    if (!expected || expected.length > 300 || mask(expected) !== expected)
      throw new UiError("Use short non-sensitive text.");
    return;
  }
  if (
    !/^(visible|hidden|enabled|disabled|checked|unchecked|pressed|expanded|editable|readonly|valid|invalid|retained|count=\d{1,9})$/.test(
      value,
    )
  )
    throw new UiError("Use a supported UI check.");
}
function validateTarget(step: Step) {
  const { op, value, scope } = step;
  const target = step.target ?? "";
  if (op === "wait" && (!target.trim() || value != null))
    throw new UiError("Use a target for wait and omit value.");
  if (!target.trim()) throw new UiError("Give a target.");
  if ((["fill", "select"].includes(op) && value == null) || (op === "press" && !value))
    throw new UiError("Provide a value or key.");
  if (["click", "hover"].includes(op) && value != null) throw new UiError("Omit value for click or hover.");
  if (op === "check") check(step);
  if ((target.includes(":") || scope != null) && !ref.test(target)) validateSelector(target, op === "check");
}
function validateStep(step: Step) {
  const { save_as: name, scope, value, op, target } = step;
  if (name != null && (!name.trim() || name.includes(":") || SHORT_REF.test(name) || !identity(name)))
    throw new UiError("Use a short non-sensitive intent name.");
  if (op === "goto") {
    if (!target?.trim() || [value, name, scope].some((v) => v != null))
      throw new UiError("Put the goto URL in target only.");
  } else if (op === "back" || op === "reload") {
    if ([target, value, name, scope].some((v) => v != null)) throw new UiError("Use back or reload alone.");
  } else if (op === "eval") {
    if (!(value ?? target)?.trim() || name || (value != null && target != null))
      throw new UiError("Use one script in value or target and omit save_as.");
  } else if (op === "press" && !target) {
    if (!value || name || scope != null) throw new UiError("Give press a key in value.");
  } else validateTarget(step);
}
function single(cmd: Act, filtered: boolean) {
  const step = cmd.steps[0];
  if (!step || cmd.steps.length !== 1 || step.value != null || step.save_as != null)
    throw new UiError("Use scroll or field_state alone.");
  if (step.op === "scroll") {
    if (!step.scope || step.target != null || filtered) throw new UiError("Use only scope with scroll.");
  } else if (!ref.test(step.target ?? "") || cmd.screenshot || cmd.snapshot || step.scope != null)
    throw new UiError("Use field_state alone with only a target Ref.");
}
export function validateAct(cmd: Act) {
  const { steps, run_id: run, find } = cmd;
  if (!/^[a-zA-Z0-9][\w.-]{0,79}$/.test(run) || !steps.length || steps.length > 20)
    throw new UiError("Use 1 to 20 steps and a simple run ID.");
  const filtered = cmd.scope !== null || find !== null;
  if (filtered && !cmd.snapshot) throw new UiError("Use snapshot=true for find or scope.");
  if (find != null && (!find.trim() || find.trim().length > 80))
    throw new UiError("Use 1 to 80 nonblank characters for find.");
  if (cmd.burst && steps.some((s) => s.op === "eval" || (s.op === "press" && !s.target?.trim())))
    throw new UiError("Burst requires scoped actions.");
  if (steps.some((s) => s.op === "scroll" || s.op === "field_state")) return single(cmd, filtered);
  for (const step of steps) validateStep(step);
}
