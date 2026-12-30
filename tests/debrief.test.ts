import { expect, test } from "vitest";
import { debrief } from "../src/surface/debrief.ts";

test("debrief recognizes public source, release identifiers and known field citations", () => {
  const release = `Dokimos 0.1.8 build=${"a".repeat(64)}`;
  expect(
    debrief(
      [
        release,
        "Review effects.allow and workspaces.trust.",
        "Record application-specific or Application-specific facts locally.",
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
  ["Review effects.allow and fern@mist.invalid", "address"],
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
