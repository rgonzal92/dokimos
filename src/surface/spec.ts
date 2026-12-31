import { safeLabel } from "../core/journey.ts";
import { type Locator, roles } from "../core/models.ts";
import { ensure, identifier } from "../core/report/index.ts";
import { fence } from "../core/sanitize.ts";
import { specEvidence } from "../store/spec.ts";
import { writeSpec } from "./spec-file.ts";

type Evidence = ReturnType<typeof specEvidence>;
const unsafe = "Unsupported or private locator. Use a stable public control.";
const quote = (value: string) => JSON.stringify(value);
function locator(a: Locator) {
  const { test_id, aria_name, aria_role, stable_selector: css } = a;
  let root = "page";
  const chain = a.frame_chain ? a.frame_chain.split(" >> ") : [];
  ensure(chain.length <= 8, unsafe);
  for (const part of chain) {
    ensure(
      safeLabel(part) && /^(?:#[\w-]+|iframe(?:\[(?:name|title|data-testid)=[\w-]+\])?)$/.test(part),
      unsafe,
    );
    root += `.frameLocator(${quote(part)})`;
  }
  if (test_id) {
    ensure(safeLabel(test_id), unsafe);
    return `${root}.getByTestId(${quote(test_id)})`;
  }
  if (aria_role && aria_name) {
    ensure(roles.includes(aria_role) && safeLabel(aria_name), unsafe);
    return `${root}.getByRole(${quote(aria_role)}, { name: ${quote(aria_name)}, exact: true })`;
  }
  ensure(css && safeLabel(css) && /^[.#][a-zA-Z_][\w-]*$/.test(css), unsafe);
  return `${root}.locator(${quote(css)})`;
}
const matchers: Record<string, string> = {
  visible: "toBeVisible()",
  hidden: "toBeHidden()",
  disabled: "toBeDisabled()",
  enabled: "toBeEnabled()",
  editable: "toBeEditable()",
  checked: "toBeChecked()",
  unchecked: "not.toBeChecked()",
  readonly: 'toHaveAttribute("readonly")',
  pressed: 'toHaveAttribute("aria-pressed", "true")',
  expanded: 'toHaveAttribute("aria-expanded", "true")',
};
function assertion(value: string) {
  if (value.startsWith("text=")) {
    const literal = value
      .slice(5)
      .trim()
      .replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    return `toContainText(new RegExp(${quote(`^\\s*${literal}\\s*$`)}), { useInnerText: true })`;
  }
  if (/^count=\d{1,9}$/.test(value)) return `toHaveCount(${Number(value.slice(6))})`;
  const matcher = matchers[value];
  ensure(matcher, "Unsupported assertion.");
  return matcher;
}

function visit(route: string) {
  return `page.goto(${quote(route.replaceAll(/\/:id(?=\/|$)/g, "/<TODO_RECORD_ID>"))})`;
}
function action({ anchor, step }: Evidence["steps"][number]) {
  const { op, route, value } = step;
  if (op === "goto") return visit(route);
  ensure(anchor, unsafe);
  const target = locator(anchor);
  if (op === "check") return `expect(${target}).${assertion(value ?? "")}`;
  if (op === "wait") return `${target}.waitFor()`;
  if (op === "press") return `${target}.press(${quote(value ?? "")})`;
  if (op === "fill" || op === "select")
    return `${target}.${op === "fill" ? "fill" : "selectOption"}("<TODO_TEST_VALUE>")`;
  return `${target}.${op}()`;
}

function draft(data: Evidence) {
  const { run, finding, steps, objects, routes } = data;
  ensure(safeLabel(run) && safeLabel(data.case), "Use public Run and Test Case identifiers.");
  const source = `${finding ? `Finding ${finding} · ` : ""}Run ${run} · Case ${data.case} · ${data.verdict}`;
  const lines = [
    "// UNVERIFIED DRAFT — review selectors, test data, and run npx playwright test before committing",
    `// ${source}`,
    `// Page ${routes.join(" → ")}`,
  ];
  if (objects.length) lines.push(`// Page Objects to consider: ${objects.slice(0, 12).join(", ")}`);
  if (objects.length > 12) lines.push(`// ${objects.length - 12} more Page Objects omitted.`);
  lines.push(
    'import { expect, test } from "@playwright/test";',
    "",
    `test.skip(${quote(source)}, async ({ page }) => {`,
  );
  const first = steps[0]?.step;
  if (first && first.op !== "goto") lines.push(`  await ${visit(first.route)};`);
  for (const entry of steps) {
    if (entry.anchor && entry.step.value?.startsWith("text="))
      lines.push(`  await expect(${locator(entry.anchor)}).toBeVisible();`);
    lines.push(`  await ${action(entry)};`);
  }
  return [...lines, "});", ""].join("\n");
}

const usage = "Use export spec ID [--case ID] [--out PATH] [--overwrite].";
export function exportSpec([mode, id, ...args]: string[], workspace = process.cwd()) {
  ensure(mode === "spec" && id, usage);
  identifier(id);
  const options = new Map<string, string>();
  while (args.length) {
    const key = args.shift();
    ensure(key && ["--out", "--case", "--overwrite"].includes(key) && !options.has(key), usage);
    const value = key === "--overwrite" ? "yes" : args.shift();
    ensure(value && !value.startsWith("-"), usage);
    options.set(key, value);
  }
  const body = draft(specEvidence(workspace, id, options.get("--case")));
  const path = writeSpec(workspace, id, body, {
    out: options.get("--out"),
    overwrite: options.has("--overwrite"),
  });
  return fence(`Saved ${path}\n${body}`, { maxLines: 420, maxChars: 65536 });
}
