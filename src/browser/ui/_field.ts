import { hash } from "node:crypto";
import type { ElementHandle, Locator } from "playwright-core";
import type { Step } from "../types.ts";
import type { Controls } from "./_control.ts";
import { UiError } from "./_types.ts";

const unavailable = "Verify the same visible, non-private field with a stable target and an observed change.";
async function compare(controls: Controls, node: ElementHandle<Element>, expected: string) {
  if (!(await node.isVisible()) || (await controls.masked(node))) throw new UiError(unavailable);
  const result = await node.evaluate((el, value) => {
    if (!el.isConnected || !el.checkVisibility()) return;
    const name = el.getAttribute("name") || "";
    const key = [el.tagName, el.id, el.getAttribute("data-testid"), name];
    if (
      !key.slice(1).some(Boolean) ||
      /password|secret|token|otp|credit.card|cvv|passcode/i.test(key.join(" "))
    )
      return;
    if (el instanceof HTMLSelectElement && !el.multiple) {
      const option = el.selectedOptions[0];
      return { key, match: !!option && (option.value === value || option.label === value) };
    }
    if (
      el instanceof HTMLTextAreaElement ||
      (el instanceof HTMLInputElement && ["text", "number", "search"].includes(el.type))
    )
      return { key, match: el.value === value };
  }, expected);
  if (!result) throw new UiError(unavailable);
  const frame = await node.ownerFrame();
  const [route, , url] = controls.location();
  if (!frame || !route || !url || (frame.parentFrame() && !controls.field?.framed))
    throw new UiError(unavailable);
  return {
    key: hash("sha256", JSON.stringify([route, controls.field?.target, result.key])),
    match: result.match,
    url,
  };
}

export async function fieldEdit(controls: Controls, step: Step, node: ElementHandle<Element>) {
  const field = controls.field;
  const expected = field?.expected;
  if (!expected || !["fill", "select"].includes(step.op) || !field || field.target !== step.target) return;
  if (step.value !== expected) throw new UiError("The proposed value differs from the persistence case.");
  const before = await compare(controls, node, expected);
  if (before.match) throw new UiError("Field already matches. Use a different initial state.");
  return async () => {
    const after = await compare(controls, node, expected);
    if (!after.match || before.key !== after.key || before.url !== after.url)
      throw new UiError("Edit unverified. Inspect the record. Never replay.");
    field.save({ key: after.key, phase: "changed" }, after.url);
  };
}

export async function fieldCheck(
  controls: Controls,
  step: Step,
  element: Locator,
  hold: (el: Locator, node: ElementHandle<Element>) => Promise<void>,
) {
  const field = controls.field;
  if (!field?.expected || !field.changed || field.target !== step.target) throw new UiError(unavailable);
  const node = await element.elementHandle({ timeout: 500 });
  if (!node) throw new UiError(unavailable);
  await hold(element, node);
  const result = await compare(controls, node, field.expected);
  if (result.key !== field.changed) throw new UiError(unavailable);
  field.save({ key: result.key, phase: result.match ? "match" : "different" }, result.url);
  return result.match;
}
