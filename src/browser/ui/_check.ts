import type { ElementHandle, Locator } from "playwright-core";
import type { JourneyStep } from "../../core/journey.ts";
import type { Step } from "../types.ts";
import { type Controls, fields } from "./_control.ts";
import type { Edits } from "./_edit.ts";
import { fieldCheck } from "./_field.ts";
import { buttonState, checked, interactive } from "./_probes.ts";
import { read } from "./_script.ts";
import { type StepObservation, UiError } from "./_types.ts";
import { absent, roles } from "./_validate.ts";

export const explicitRole = `el => el.getAttribute('role')?.toLowerCase().split(/\\s+/).find(role=>${JSON.stringify([...roles, "mark"])}.includes(role))`;
const checkedState = checked.replace("EXPLICIT_ROLE", explicitRole);
async function match(node: ElementHandle, value: string) {
  if (value === "disabled" || value === "enabled") return (await node.isEnabled()) === (value === "enabled");
  if (value === "editable") return (await node.isEditable()) && (await read(node, interactive)) === true;
  if (value === "readonly")
    return node.evaluate(
      (el) =>
        el instanceof Element &&
        el.hasAttribute("readonly") &&
        (el instanceof HTMLTextAreaElement ||
          (el instanceof HTMLInputElement &&
            [
              "text",
              "search",
              "url",
              "tel",
              "email",
              "password",
              "number",
              "date",
              "month",
              "week",
              "time",
              "datetime-local",
            ].includes(el.type))),
    );
  if (value === "checked" || value === "unchecked")
    return (await read(node, checkedState)) === (value === "checked");
  if (value === "pressed" || value === "expanded") return (await read(node, buttonState, value)) === true;
  if (value.startsWith("text=")) {
    if (!(await node.isVisible())) return false;
    return node.evaluate(
      (el, { exclude, expected }) => {
        if (!(el instanceof Element) || el.closest(exclude) || el.querySelector(exclude)) throw new Error();
        return el instanceof HTMLElement && Reflect.get(el, "innerText").trim() === expected;
      },
      { exclude: fields, expected: value.slice(5).trim() },
    );
  }
  throw new UiError("UI check unavailable. Fill this control in the current run first.");
}
function failed(value: string): StepObservation {
  return { error: `UI check failed (${value.split("=")[0]}).`, check_failed: true };
}
export async function precheck(controls: Controls, steps: Step[]) {
  if (!steps.every((step) => step.op === "check")) return;
  for (const [index, step] of steps.entries()) {
    if (step.value?.startsWith("count=") || !step.target?.match(/^(role|testid|css|text):/)) continue;
    const { element } = await controls.resolve(step);
    if ((await element.count()) > 1)
      throw new UiError(
        `UI check unavailable. Step ${index + 1} matches several elements. Use a fresh Snapshot Ref.`,
      );
  }
}
type Hold = (element: Locator, node: ElementHandle<Element> | null) => Promise<void>;
async function matches(
  element: Locator,
  value: string,
  count: number,
  hold: Hold,
  edits: Edits,
  record?: (node: ElementHandle<Element>) => Promise<void>,
) {
  const counting = value.startsWith("count=");
  if (!counting && count > 1) throw new UiError("UI check unavailable. More than one match.");
  const simple = counting || value === "visible" || value === "hidden";
  const test = (visible: boolean) =>
    counting ? count === Number(value.slice(6)) : visible === (value === "visible");
  if (count !== 1) return simple && test(!counting && (await element.isVisible()));
  const edit = ["valid", "invalid", "retained"].includes(value);
  const node = simple
    ? await element.elementHandle({ timeout: 500 }).catch(() => null)
    : await element.elementHandle(edit ? { timeout: 500 } : {});
  if (!node) {
    await hold(element, null);
    return test(!counting && (await element.isVisible()));
  }
  let visible = false;
  try {
    visible = await node.isVisible();
    if (visible) await hold(element, node);
    const passed = edit ? await edits.check(node, value) : simple ? test(visible) : await match(node, value);
    await record?.(node);
    return passed;
  } finally {
    if (!visible) await node.dispose();
  }
}
export async function check(
  controls: Controls,
  step: Step,
  edits: Edits,
  hold: Hold,
  journey?: JourneyStep[],
) {
  const { element, cached } = await controls.resolve(step);
  const value = step.value ?? "";
  const count = await element.count();
  if (
    cached &&
    (await element.evaluateAll((els) => els.some((e) => e.closest("tr,li,[role=row],[role=listitem]"))))
  )
    throw new UiError("Verify the row using a fresh Snapshot Ref.");
  if (cached && !absent(step) && !count) return failed(value);
  try {
    if (count === 1 && value.startsWith("text=") && (await controls.masked(element)))
      throw new UiError("UI check unavailable for a private field.");
    if (value === "persisted") return (await fieldCheck(controls, step, element, hold)) ? {} : failed(value);
    const location = journey && controls.location();
    if (journey && count !== 1 && value.startsWith("count=") && location?.[0]) {
      journey.push({ op: "check", route: location[0], value });
    }
    const passed = await matches(
      element,
      value,
      count,
      hold,
      edits,
      journey && ((node) => controls.record(journey, step, node, cached, location)),
    );
    return passed ? {} : failed(value);
  } catch (error) {
    if (error instanceof UiError) throw error;
    throw new UiError("UI check unavailable. Verify target and readiness.");
  }
}
