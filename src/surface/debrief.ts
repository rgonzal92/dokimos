import { readdirSync } from "node:fs";
import { join, resolve } from "node:path";
import { shippedFiles } from "../core/build.ts";
import { readRegular } from "../core/files.ts";
import { mask } from "../core/sanitize.ts";

function words(names: string) {
  return new Set(names.trim().split(/\s+/));
}
const names = words(`.dokimos/config.toml counted.allow effects.allow jira.allow knowledge.allow console.allow
console-raw.jsonl report.jsonl GLOSSARY.md tsconfig.json jsconfig.json map.db ledger.db
Component-to-Backend parameter-compatible application-specific Application-specific fault.independent_evidence independent_evidence
review.item review.source review.reference review.evidence review.acknowledged review.resolved
start.cases[].criteria start.cases[].id plan.cases[].id start.pages start.selected start.cases
decision.expected decision.source decision.checkpoint decision.note decision.attempt
batch.revision batch.record batch.attempt batch.visit assessment.actual assessment.conclusion`);
const fields = words("batch.build decision.case decision.live batch.case assessment.case fault.case");
const labels = words(`frame_load_incomplete incomplete_unsupported_content incomplete_unreadable_json
incomplete_unexpected_shape`);

function publicSource() {
  const root = resolve(import.meta.dirname, "../..");
  const files = new Set<string>(),
    lines = new Set<string>();
  const paths = ["GLOSSARY.md", "scripts/check-env"];
  try {
    paths.push(
      ...shippedFiles(root).filter((path) => !path.startsWith("dist/") && path !== "package-lock.json"),
    );
    paths.push(
      ...readdirSync(join(root, "docs/adr"))
        .filter((file) => file.endsWith(".md"))
        .map((file) => `docs/adr/${file}`),
    );
  } catch {
    // An incomplete install can only exempt verified source.
  }
  for (const file of paths) {
    try {
      const text = readRegular(join(root, file), { limit: 1_000_000, private: false }).toString("utf8");
      files.add(file);
      for (const line of text.split("\n")) lines.add(line.trim());
    } catch {
      // Missing, linked and unreadable files are never approved.
    }
  }
  return { files, lines };
}

const site = /\b(?:\d{1,3}\.){3}\d{1,3}\b|:\/\/|@[\w.-]+|\b[\w-]{1,63}\.[a-z]{2,63}\b/iu;
const pathPattern = /\/home\/|\/users\/|~\/|\\users\\/i;
const privateId = /\b[\w-]{20,}\b|\b\d{8,}\b/;
const token =
  /(?<![^\s("'\x60])[\w./-]+(?:\[(?:\d{1,5}|\.{3})?\][\w.-]*)*(?<!\.)(?::\d{1,5}(?:-\d{1,5})?)?(?=[.,;:!?)"'\x60]*(?:\s|$))/g;
const release =
  /(?<![^\s("'\x60])(?:Dokimos |version=)\d{1,4}(?:\.\d{1,4}){2} (?:build=[0-9a-f]{64}|commit=[0-9a-f]{40})(?=[.,;:!?)"'\x60]*(?:\s|$))/g;

function review(line: string, files: Set<string>) {
  const rest = line
    .replace(release, " ")
    .replace(/"(\w+)"(?=\s*:)/g, (all, key) => (labels.has(key) ? " " : all))
    .replace(
      /(?<=Invalid )[a-z_]+\.[a-z_]+(?=\. Supply )|(?<!\S)[a-z_]+\.[a-z_]+(?= is required\. Supply )/g,
      (key) => (fields.has(key) ? " " : key),
    )
    .replace(/(?<!\S)--paste @file(?=[.,;:!?]*(?:\s|$))/g, " ")
    .replace(token, (value) => {
      const name = value.replace(/\[[^\]]+\]/g, "[]");
      return names.has(name) || files.has(name.split(":")[0] ?? "") ? " " : value;
    });
  const issues = [];
  if (site.test(rest)) issues.push("address");
  if (pathPattern.test(rest)) issues.push("path");
  if (privateId.test(rest)) issues.push("identifier");
  if (mask(line) !== line) issues.push("secret");
  return issues;
}

export function debrief(input: string) {
  if (!input.trim() || input.length > 65536) throw new Error("Review a draft of 1 to 65536 characters.");
  const { files, lines } = publicSource();
  const flagged = [];
  for (const [i, line] of input.split(/\r\n?|\n/).entries()) {
    const stripped = line.trim();
    if (lines.has(stripped) || lines.has(stripped.replace(/^\d{1,5}(?::|\s)\s*/, ""))) continue;
    const issues = review(line, files);
    if (issues.length) flagged.push(`Review line ${i + 1} for private details. Found ${issues.join(", ")}.`);
  }
  if (flagged.length) throw new Error(flagged.join("\n"));
  return "No pattern matched. Complete a manual review before sharing.";
}
