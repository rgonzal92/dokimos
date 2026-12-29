import * as v from "valibot";
import { modes, operations } from "./operations.ts";

const text = v.string();
const optionalText = v.nullish(text, null);
const int = v.pipe(v.number(), v.integer());
export const locator = v.object({
  area: v.optional(text),
  page_id: int,
  intent: text,
  frame_chain: v.optional(text, ""),
  test_id: optionalText,
  aria_role: optionalText,
  aria_name: optionalText,
  stable_selector: optionalText,
});
export type Locator = v.InferOutput<typeof locator>;

export const finding = v.object({
  route: text,
  title: text,
  symptom: text,
  severity: v.optional(text, "medium"),
  ticket_key: optionalText,
  endpoint: optionalText,
  http_status: v.nullish(v.pipe(int, v.minValue(100), v.maxValue(599)), null),
  screenshot_path: optionalText,
});
export type Finding = v.InferOutput<typeof finding>;

const step = v.strictObject({
  op: v.picklist(operations),
  target: optionalText,
  value: v.nullish(text),
  scope: v.nullish(text),
  save_as: v.nullish(text),
  dialog: v.nullish(text),
});
const off = v.optional(v.boolean(), false);
export const act = v.strictObject({
  steps: v.pipe(v.array(step), v.minLength(1), v.maxLength(20)),
  run_id: v.optional(text, "local"),
  plan: v.optional(v.unknown()),
  screenshot: off,
  snapshot: v.optional(v.boolean()),
  snapshot_id: optionalText,
  scope: optionalText,
  find: optionalText,
  burst: off,
});
type Act = v.InferOutput<typeof act>;

export const SHORT_REF = /^(?:f\d+(?:e\d+)?|e\d+)$/;
const ref = new RegExp(`^(?:(s\\d+):)?${SHORT_REF.source.slice(1)}`);

function qualifyRef(token: string | null, snapshot: string | null, absent = false) {
  if (!token) return token;
  const match = ref.exec(token);
  if (!match) return token;
  if (!match[1]) {
    if (!snapshot) throw new Error("Add snapshot_id from the snapshot's first line to use short refs.");
    return `${snapshot}:${token}`;
  }
  if (snapshot && snapshot !== match[1]) {
    const hint = absent
      ? "Use a stable selector (role:, testid:, text:, or simple css:) in the verified scope."
      : "Use one snapshot per call.";
    throw new Error(`Ref is from a different snapshot than snapshot_id. ${hint}`);
  }
  return token;
}

export function qualify(command: Act): Act {
  const id = command.snapshot_id;
  if (id !== null && !/^s\d+$/.test(id))
    throw new Error("Copy snapshot_id from the first line of a snapshot, such as s12.");
  const steps = command.steps.map((step) => ({
    ...step,
    target:
      step.op === "goto" || step.op === "eval"
        ? step.target
        : qualifyRef(step.target, id, step.op === "check" && /^(hidden|count=0+)$/.test(step.value ?? "")),
    ...(typeof step.scope === "string" ? { scope: qualifyRef(step.scope, id) } : {}),
  }));
  return { ...command, steps, scope: qualifyRef(command.scope, id) };
}

const blank = v.optional(text, "");
export const effect = v.object({
  line: int,
  action: text,
  subject: text,
  value: blank,
  when: blank,
  binding: blank,
  guards: v.optional(v.array(text), () => []),
  storage: blank,
  hidden: blank,
  shared_input: off,
});
export type Effect = v.InferOutput<typeof effect>;
export function hasUnknown({ subject, value, when }: Effect) {
  return [subject, value, when].some((s) => s.replaceAll("??", "").includes("?"));
}
export function settingKey({ action, subject, storage }: Effect) {
  if (!["reads", "writes"].includes(action) || subject === "?") return "";
  return storage ? `${storage}:${subject}` : subject;
}

const group = v.picklist(["visible", "inactive", "unknown"]);
export const fieldState = v.strictObject({
  type: v.literal("number"),
  editable: v.boolean(),
  required: v.boolean(),
  focused: v.boolean(),
  min_present: v.boolean(),
  max_present: v.boolean(),
  aria_invalid: v.picklist(["true", "false", "absent", "other"]),
  group_start: group,
  group_end: group,
});
export const snapshot = v.strictObject({
  scope: optionalText,
  max_lines: v.optional(int, 120),
  cursor: optionalText,
  find: optionalText,
  snapshot_id: optionalText,
});
export const reset = v.strictObject({ reload_auth: v.optional(v.boolean(), true) });
const optionalInt = v.nullish(int, null);
export const sourceExtension = /\.(?:[cm]?[tj]sx?|cs|graphql|gql|json|ya?ml)$/i;
export const mapQuery = v.strictObject({
  mode: v.picklist(modes),
  target: optionalText,
  focus: optionalText,
  gaps: optionalText,
  setting: optionalText,
  criterion: optionalText,
  cite: optionalText,
  page: optionalInt,
  top: v.optional(int, 10),
  source: optionalInt,
  files: off,
  details: off,
  reason: optionalText,
  after: optionalText,
  timeout: v.nullish(v.number(), null),
  max_nodes: optionalInt,
});

export function packageImport(ref: string) {
  return ref.includes("#") && ![".", "@/", "~/", "#", "/"].some((prefix) => ref.startsWith(prefix));
}
function list<T extends v.GenericSchema>(item: T) {
  return v.optional(v.array(item), () => []);
}
const strings = list(text);
const pair = v.tuple([text, text]);
const numbered = v.tuple([int, text]);
const zero = v.optional(int, 0);
const input = v.object({
  field: text,
  binding: text,
  line: int,
  target: blank,
  prop: blank,
  parent: blank,
  state: blank,
  producer: blank,
  call_line: zero,
  uncertain: off,
});
const frame = v.object({
  config: text,
  line: int,
  matcher: blank,
  fields: strings,
  checked: strings,
  route: blank,
  producers: v.optional(v.record(text, v.tuple([text, int])), () => ({})),
  sender: blank,
  factory: blank,
  env: blank,
  state: blank,
  paths: strings,
  guard: zero,
  issue: blank,
});
const controlRules = v.tuple([int, int, list(int), blank, blank]);
export const codeSymbol = v.object({
  end_line: zero,
  kind: text,
  name: text,
  line: int,
  refs: list(pair),
  rules: list(v.tuple([text, text, text])),
  control_rules: list(controlRules),
  aliases: strings,
  effects: list(effect),
  inputs: list(input),
  frame: v.nullish(frame, null),
  route_matcher: off,
  frame_factory: off,
  parameters: strings,
  method: blank,
  checks: list(numbered),
  ambiguous: off,
  exported: off,
  forwards: off,
  wrapped: v.optional(v.record(text, numbered), () => ({})),
  clients: list(numbered),
  reason: blank,
  category: blank,
  owner: v.optional(v.union([text, v.array(text)]), ""),
  issues: strings,
  controls: list(v.tuple([locator, text])),
  frames: strings,
  links: list(pair),
  headings: strings,
  spreads: strings,
  fragments: strings,
});

const counts = v.record(text, int);
const checkResult = v.object({
  case: text,
  attempt: int,
  batch: text,
  completed: int,
  screenshot: v.nullable(text),
  counts: v.nullable(counts),
  error: v.nullable(text),
  duration_ms: int,
  errors_observed: v.array(text),
});
const stepResult = v.object({
  ok: v.boolean(),
  steps_completed: int,
  current_url: text,
  matched_route: optionalText,
  route_status: v.optional(v.literal("unmapped")),
  healed_locators: strings,
  errors_observed: strings,
  screenshot_path: optionalText,
  auth_expired: off,
  error: optionalText,
  eval_results: strings,
  evidence: v.nullish(counts, null),
  cache: list(v.tuple([int, text, text])),
  field_state: v.optional(fieldState),
  prior_activity: v.optional(text),
  snapshot: v.optional(text),
  check_failed: v.optional(v.boolean()),
  halted: v.optional(v.picklist(["unsent", "read", "cropped"])),
  batch: v.optional(text),
  dialogs: v.optional(v.array(text)),
  tabs: v.optional(v.array(text)),
  covered: v.optional(v.picklist(["frame", "proof"])),
  stop_screenshot: v.optional(text),
  start_check: v.optional(text),
  query_keys: v.optional(v.array(text)),
  checks: v.optional(v.array(checkResult)),
  unattempted: v.optional(v.array(text)),
});
export const outcome = v.object({ text: blank, result: v.nullish(stepResult, null), error: blank });

export const roles =
  "alert alertdialog application article banner blockquote button caption cell checkbox code columnheader combobox complementary contentinfo definition deletion dialog directory document emphasis feed figure form generic grid gridcell group heading img insertion link list listbox listitem log main marquee math menu menubar menuitem menuitemcheckbox menuitemradio meter navigation none note option paragraph presentation progressbar radio radiogroup region row rowgroup rowheader scrollbar search searchbox separator slider spinbutton status strong subscript superscript switch tab table tablist tabpanel term textbox time timer toolbar tooltip tree treegrid treeitem".split(
    " ",
  );
