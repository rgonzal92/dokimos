import { hash } from "node:crypto";
import { isWorkspaceTrusted } from "../core/files.ts";
import { jiraCitation } from "../core/jira-claims.ts";
import { capLines, evidenceText, mask } from "../core/sanitize.ts";
import { field, type Jira } from "./_auth.ts";
import { flatten, section, validContent } from "./_content.ts";
import { conflicts, criterion } from "./_lines.ts";

type Source = { label: string; text: string; valid: boolean };
type Rule = { expected: string; labels: string[]; approved: boolean };
function collect(sources: Source[], matched: Set<string>) {
  const rules = new Map<string, Rule>();
  const reviewed: string[][] = [];
  for (const { text, label, valid } of sources) {
    const trusted = valid && matched.has(label);
    if (trusted) reviewed.push([label, mask(text)]);
    for (const line of text.split("\n")) {
      const { expected, normalized, clear } = criterion(line);
      if (!expected) continue;
      const approved = trusted && clear && line === evidenceText(line);
      const id = `${approved}:${normalized}`;
      const rule = rules.get(id) ?? { expected, labels: [] as string[], approved };
      if (!rule.labels.includes(label)) rule.labels.push(label);
      rules.set(id, rule);
    }
  }
  return { rules: [...rules.values()], revision: hash("sha256", JSON.stringify(reviewed)).slice(0, 16) };
}
function claims(site: string, key: string, sources: Source[], matched: Set<string>) {
  const { rules, revision } = collect(sources, matched);
  const disputed = conflicts(rules.filter((r) => r.approved).map((r) => r.expected));
  return rules.map(({ expected, labels, approved }) => {
    const source = jiraCitation(site, key, labels, approved ? revision : undefined);
    return {
      status: approved ? (disputed.has(expected) ? "Conflict" : "Approved") : "Lead",
      source,
      expected,
    };
  });
}
export function extract(
  fields: Record<string, unknown>,
  jira: Jira,
  site: string,
  key: string,
  workspace?: string,
) {
  const name = jira.acceptance_criteria_field;
  const raw = field.test(name) ? fields[name] : undefined;
  const { description, body, valid, ambiguous } = section(fields.description);
  const sources = [
    { label: name, text: flatten(raw).trim(), valid: !ambiguous && validContent(raw) },
    { label: "section", text: body.trim(), valid },
  ];
  const criteria = mask(
    sources
      .map((s) => s.text)
      .filter(Boolean)
      .join("\n"),
  );
  if (!site) return { description: mask(description).trim(), criteria, claims: [], grant_note: "" };
  const project = key.split("-")[0] ?? "";
  const matched = new Set<string>();
  const trusted =
    !!workspace &&
    site === jira.trusted_criteria_site &&
    project === jira.project_key &&
    isWorkspaceTrusted(workspace);
  if (trusted) for (const label of jira.trusted_criteria) matched.add(label);
  const missing = sources
    .filter((s) => s.text && !matched.has(s.label))
    .map((s) => s.label)
    .join(", ");
  const scope = capLines(`${site} ${project} ${missing}`, { maxLines: 1, maxChars: 480 });
  const note = `Workspace trust or [jira].trusted_criteria required for ${scope}.`;
  return {
    description: mask(description).trim(),
    criteria,
    claims: claims(site, key, sources, matched),
    grant_note: missing ? note : "",
  };
}
