import { expect, test } from "vitest";
import { debrief } from "../src/surface/debrief.ts";

test("debrief recognizes public source, release identifiers and known field citations", () => {
  const release = `Dokimos 0.1.8 build=${"a".repeat(64)}`;
  expect(
    debrief(
      [
        release,
        "Review jira.allow and knowledge.allow.",
        "See src/store/db.ts:12-13, skills/run/SKILL.md:4.",
        "Provide separate fault.independent_evidence or use category unknown.",
        "Invalid decision.case. Supply a string.",
        "Copy start.cases[0].criteria and plan.cases[].id.",
        '12: export const ACTIVE_RUN_PREFIX = ".active-";',
        '{"evidence":{"frame_load_incomplete":1,"incomplete_unreadable_json":2}}',
      ].join("\n"),
    ),
  ).toMatch(/manual review/);
});

test.each([
  ["review.item@host", "address"],
  ["batch.build", "address"],
  ["Use review.item, password=hunter2", "secret"],
  ["fault.independent_evidence.example.test", "address, identifier"],
  ["/home/hidden/.dokimos/config.toml", "address, path"],
  ["Review jira.allow and fern@mist.invalid", "address"],
  [".dokimos/config.toml /home/hidden", "path"],
  [`build=${"a".repeat(64)}`, "identifier"],
  ["review.item:8080", "address"],
  ["1".repeat(8), "identifier"],
  ['{"unlisted_private_label":1}', "identifier"],
])("debrief flags private text but never repeats it (%s)", (line, kinds) => {
  expect(() => debrief(`Safe line\n${line}`)).toThrow(
    new Error(`Review line 2 for private details. Found ${kinds}.`),
  );
});

test("debrief refuses empty and oversized text without echo", () => {
  for (const draft of [" ", "1".repeat(65537)]) expect(() => debrief(draft)).toThrow(/^Review a draft/);
});

test.each([
  [
    "incomplete report",
    [
      "1. Interrupted browser batch — medium impact, cause unresolved",
      "   Evidence — Attempt 1, error code unknown, steps_completed unknown; missing Run Report line.",
      "   Causes — Unknown (checked src/browser/ui/_control.ts:40; missing response payload).",
      "   Recommendation — Make no change; gather missing error code before proposing any rule.",
      "   Portability — n/a (no core change).",
    ].join("\n"),
  ],
  [
    "multiple contributing causes",
    [
      "1. Lookup budget halted read-only exploration — medium impact",
      "   Causes — Traced in source (src/surface/_tools.ts:98) and Intended behavior (skills/test/verification.md).",
      "   Recommendation — Relax restriction by paginating read-only map results instead of withholding them.",
      "   Portability — Fits any unfamiliar application with large component graphs.",
    ].join("\n"),
  ],
  [
    "application-specific behavior",
    [
      "1. Custom five-minute schedule window — low impact",
      "   Causes — Application-specific workflow rule rather than a Dokimos defect.",
      "   Recommendation — Keep local: record this application-specific fact in workspace data, not core skills.",
      "   Portability — n/a (no core change).",
    ].join("\n"),
  ],
  [
    "serious false pass",
    [
      "1. Unrelated check satisfied persistence case — high severity false pass",
      "   Causes — Traced in source (src/core/report/_grade.ts:12).",
      "   Recommendation — Fix Dokimos defect immediately; a single serious false pass justifies a core fix.",
      "   Portability — Required for every unfamiliar application to keep verdicts evidence-backed.",
    ].join("\n"),
  ],
])("debrief accepts redacted %s drafts using the revised triage template", (_label, draft) => {
  expect(debrief(draft)).toMatch(/manual review/);
});

test.each([
  [
    "private path in incomplete draft",
    "Causes — Unknown (missing /home/alice/work/run.log).\nRecommendation — Make no change.",
    "address, path",
  ],
  [
    "private host in application-specific draft",
    "Recommendation — Keep local for staging.example.test.\nPortability — n/a.",
    "address",
  ],
  [
    "private identifier in multiple-cause draft",
    "Causes — Traced in source and Application-specific id req_9f8e7d6c5b4a32109876.",
    "identifier",
  ],
  [
    "secret in serious false pass draft",
    "Recommendation — Fix Dokimos defect; token=supersecretvalue leaked on retry.",
    "secret",
  ],
])("debrief still blocks %s without echoing private text", (_label, draft, kinds) => {
  expect(() => debrief(draft)).toThrow(new Error(`Review line 1 for private details. Found ${kinds}.`));
});
