import { MAX_ENTRY } from "../files.ts";
import { isPrivate, mask } from "../sanitize.ts";
import { HUNT_PAGE_LIMIT, huntPage } from "./_hunt.ts";
import { ensure, parseStart, type Start } from "./_types.ts";
export function batchRun(value: string) {
  return /^b\.[a-f0-9]{12}\.(.*)$/s.exec(value)?.[1];
}
export function isIdentifier(value: string) {
  return /^[a-z0-9][a-z0-9_.-]{0,63}$/i.test(value) && mask(value) === value;
}
export function identifier(value: string) {
  ensure(
    isIdentifier(value),
    "Use an ID of 1 to 64 non-sensitive letters, digits, dots, underscores or hyphens.",
  );
}
function unique(items: string[], name: string) {
  ensure(
    items.length === new Set(items).size && items.every((x) => x.trim() && !/[\r\n]/.test(x)),
    `Use unique nonblank entries for ${name}.`,
  );
  return new Set(items);
}
type Opening = Pick<Start, "gaps" | "questions" | "criteria" | "pages" | "cases">;
export function openingMatches(start: Opening) {
  const all = [
    ...start.gaps,
    ...start.questions,
    ...start.criteria,
    ...start.pages,
    ...start.cases.flatMap((c) => c.prerequisites),
  ];
  const fold = (x: string) => x.trim().replace(/\s+/g, " ").toLowerCase();
  const counts = new Map<string, number>();
  for (const text of all) {
    const key = fold(text);
    counts.set(key, (counts.get(key) ?? 0) + 1);
  }
  return (text: string) => counts.get(fold(text)) ?? 0;
}
export function opening(start: Start) {
  const result = new Map<string, string>();
  start.gaps.forEach((text, i) => {
    result.set(`g${i + 1}`, text);
  });
  start.questions.forEach((text, i) => {
    result.set(`q${i + 1}`, text);
  });
  const matches = openingMatches(start);
  for (const key of Object.keys(start.advisories)) {
    const text = result.get(key);
    ensure(
      key.startsWith("g") && text?.trim() && matches(text) === 1,
      "Use a distinct non-required Gap for each advisory.",
    );
    result.delete(key);
  }
  for (const [key, id] of [...Object.entries(start.observations), ...Object.entries(start.requirements)])
    ensure(
      result.has(key) &&
        start.selected.includes(id) &&
        !(Object.hasOwn(start.observations, key) && Object.hasOwn(start.requirements, key)),
      "Link observable Gaps or questions to a selected case once.",
    );
  return result;
}
export function validateEntry(json: string) {
  ensure(
    Buffer.byteLength(json) <= MAX_ENTRY,
    "Report entries are limited to 64 KiB. Shorten wording without dropping required checks or safeguards.",
  );
  ensure(mask(json) === json, "Use a redacted report entry.");
}
export function compactCases(cases: Start["cases"]) {
  return cases.map((c) => ({
    ...c,
    transition: c.transition || undefined,
    protected: c.protected || undefined,
    blocked: c.blocked || undefined,
    intent_basis: c.intent_basis || undefined,
    shared: c.shared.length ? c.shared : undefined,
    dependencies: c.dependencies.length ? c.dependencies : undefined,
    fix_components: c.fix_components.length ? c.fix_components : undefined,
  }));
}
export function checkHuntScope(start: Start) {
  if (start.command !== "bug-hunt") return;
  const selected = new Set(start.selected);
  const pages = new Set<string>();
  for (const c of start.cases) {
    if (!selected.has(c.id)) continue;
    for (const page of c.pages) {
      pages.add(huntPage(page));
      ensure(
        pages.size <= HUNT_PAGE_LIMIT,
        `Select at most ${HUNT_PAGE_LIMIT} distinct Pages for a hunt. Record omitted work as Gaps.`,
      );
    }
  }
}
export function validateStart(data: unknown) {
  const start = parseStart(data);
  const ids = unique(
      start.cases.map((c) => c.id),
      "cases",
    ),
    selected = unique(start.selected, "selected");
  ensure(
    selected.size > 0 && start.selected.every((id) => ids.has(id)),
    "Use one or more declared case IDs in start.selected.",
  );
  ensure(
    start.command !== "test" || (start.ticket.trim() && selected.size === ids.size),
    "Ticket verification needs a ticket and every case selected.",
  );
  const criteria = unique(start.criteria, "criteria"),
    pages = unique(start.pages, "pages");
  for (const c of start.cases) {
    identifier(c.id);
    passive(c);
    unique(c.prerequisites, "prerequisites");
    unique(c.dependencies, "dependencies");
    unique(c.fix_components, "fix_components");
    ensure(
      c.fix_components.every((id) => c.dependencies.includes(id)),
      "Use only declared dependencies in fix_components.",
    );
    for (const id of [...c.dependencies, ...c.shared]) identifier(id);
    ensure(!c.plan_digest || /^[0-9a-f]{32}$/.test(c.plan_digest), "Copy the case digest from its plan.");
    for (const value of unique(c.criteria, "case criteria"))
      ensure(criteria.has(value), "Copy every case criterion from the start.");
    for (const page of unique(c.pages, "case Pages"))
      ensure(pages.has(page), "Copy every case Page from the start.");
  }
  opening(start);
  return start;
}

function passive(c: Start["cases"][number]) {
  const { api, accessibility } = c;
  if (api) {
    const path = /^\/[a-z][a-z_-]{0,39}(?:\/(?:[a-z][a-z_-]{0,39}|:id)){0,5}$/i;
    ensure(
      path.test(api.path) &&
        api.path.split(":id").length <= 2 &&
        !isPrivate(api.path) &&
        !/\/(?:auth|sign[-_]?in|login|oauth|sso|logout|sign[-_]?out)\b/i.test(api.path) &&
        api.status >= 200 &&
        (api.status < 300 || api.status >= 400),
      "Use one public API path with an explicit non-redirect HTTP status.",
    );
  }
  if (accessibility) {
    const { frames, region } = accessibility;
    const selectors = region && region !== "dialog" ? [...frames, region] : frames;
    ensure(
      frames.length <= 4 &&
        selectors.every((key) => /^#[a-z][a-z0-9_-]{0,39}$/i.test(key) && !isPrivate(key)),
      "Use public accessibility region and frame IDs.",
    );
  }
}
