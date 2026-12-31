import { chain, type Fact } from "../codemap/trace/facts.ts";
import { identityConflict, obligations } from "../codemap/trace/inventory.ts";
import { evidenceText, fence, fenceJson, isPrivate, shown } from "../core/sanitize.ts";
import type { Lookup } from "../store/codemap/lookup.ts";
import { type Dossier, packetPages } from "./packet-pages.ts";

function section(title: string, lines: string[], room: number) {
  const kept: string[] = [];
  const unique = [...new Set(lines.filter(Boolean))];
  for (const line of unique) {
    room -= Buffer.byteLength(evidenceText(line)) + 1;
    if (room < 0) {
      kept.push(`Gap: ${unique.length - kept.length} additional lines omitted.`);
      break;
    }
    kept.push(line);
  }
  return [`## ${title}`, ...(kept.length ? kept : ["None"])].join("\n");
}

function factText(item: Fact) {
  return `${item.text} (${item.source})`;
}

function prerequisites(f: Fact) {
  return ["declaration", "prerequisite", "request"].includes(f.kind);
}

function evidence({ route, component, reason, details }: Dossier["pages"][number]) {
  const header = `${route} · ${component} · ${reason}`;
  const tests = details.tests
    .slice(0, 5)
    .map(
      (t) =>
        `Existing Test ${t.file}:${t.line} ${t.title} ${[t.link ?? "", ...t.checks].filter(Boolean).join(" · ")}`,
    );
  if (details.testCount > tests.length)
    tests.push(`Gap: ${details.testCount - tests.length} additional Existing Tests omitted.`);
  return [header, ...details.samples, ...tests];
}

function packet({ pages, general, gaps }: Dossier) {
  const files = pages.flatMap((p) => p.nodes.map((n) => shown(`${n.repo}:${n.path}`)));
  const nodes = [...new Set(pages.flatMap((p) => p.nodes))];
  const rules = pages.flatMap((p) => [
    p.route,
    ...p.facts.filter((f) => !prerequisites(f) && f.kind !== "link").map(factText),
  ]);
  const access = pages.flatMap((p) => p.facts.filter(prerequisites).map((f) => `${p.route} ${factText(f)}`));
  const controls = pages.flatMap((p) => p.details.controls.map((c) => `${p.route} ${c}`));
  const regressed = pages.reduce((sum, p) => sum + p.details.regressed, 0);
  if (regressed) controls.unshift(`Warning: a11y_regressed=${regressed}`);
  const findings = pages.flatMap((p) =>
    p.details.findings.slice(0, 5).map((f) => `${p.route} ${f.status} ${f.severity} ${f.title} (${f.id})`),
  );
  const missing =
    pages.reduce((s, p) => s + p.details.omitted + p.details.findings.length, 0) - findings.length;
  if (missing) findings.unshift(`Gap: ${missing} active Findings omitted. Check Findings for these Pages.`);
  const cachedFacts = pages.flatMap((p) =>
    p.details.appFacts.map((f) => {
      const meta = [f.role && `role=${f.role}`, f.build && `build=${f.build}`, f.source]
        .filter(Boolean)
        .join(", ");
      return `${p.route} [cached observation] ${f.summary}${meta ? ` (${meta})` : ""}`;
    }),
  );
  const parts = [
    section("Touched Files", files, 400),
    section("Impacted Pages & Iframes (with sample URLs)", pages.flatMap(evidence), 3200),
    section("Component-to-Backend Chain (repo:path:line)", nodes.map(chain), 1800),
    section("Candidate Rules by Page (Constraints and Conditions)", rules, 5900),
    section("Rules and Prerequisites", [...access, ...general.map(factText)], 5900),
    section("Cached Locators (effects unknown)", controls, 1300),
    ...(cachedFacts.length
      ? [section("Cached Application Facts (observations only)", [...new Set(cachedFacts)].slice(0, 3), 600)]
      : []),
    section("Known Open Findings", findings, 1400),
    section("Gaps", gaps, 2500),
  ];
  return fence(parts.join("\n\n"), { maxBytes: 23600, maxChars: 24000, maxLines: 2000, wholeLines: true });
}

function inventory(
  { pages, general, generation, more, gaps }: Dossier,
  details: boolean,
  { list, omitted } = obligations(pages, general),
) {
  const counts = { pages: more.length, obligations: omitted, tests: 0, findings: 0 };
  const shownPages = pages.map(({ route, component, reason, views, details: data, frame, nodes }) => {
    const { tests, candidateTests, findings, samples, controls } = data;
    counts.tests += data.testCount - tests.length;
    counts.findings += data.omitted;
    return {
      route,
      component,
      location: nodes
        .filter((n) => n.kind === "component")
        .slice(0, 1)
        .map((n) => shown(`${n.repo}:${n.path}:${n.line}`))[0],
      reason,
      views,
      tests,
      findings,
      obligations: list(route),
      ...(details
        ? {
            samples,
            controls,
            frame: isPrivate(frame) ? "[withheld]" : frame,
            ...(candidateTests.length ? { candidate_tests: candidateTests } : {}),
          }
        : {}),
    };
  });
  return {
    schema_version: 1,
    generation,
    pages: shownPages,
    general: list(""),
    gaps,
    omitted: counts,
    omitted_routes: more,
  };
}

export function emptyInventory(gaps: string[]) {
  return fenceJson(inventory({ pages: [], general: [], generation: "", more: [], gaps }, false));
}

export function report(
  map: Lookup,
  q: { target: string | null; inventory: boolean; details: boolean },
  forTicket = false,
) {
  const dossier = packetPages(map, q.target ?? "", q.details, q.inventory);
  if (q.details || q.inventory) {
    const leads = forTicket ? dossier.pages.filter((p) => p.shared).map((p) => p.route) : [];
    if (leads.length) dossier.pages = dossier.pages.filter((p) => !p.shared);
    const rows = obligations(dossier.pages, dossier.general);
    if (!rows.bases) return { outcome: "invalid" as const, text: identityConflict };
    const data = inventory(dossier, q.details, rows);
    return {
      outcome: "ok" as const,
      text: "",
      data: q.details ? data : { ...data, bases: rows.bases, shared_leads: leads },
    };
  }
  return { outcome: "ok" as const, text: packet(dossier), saved: map.saved };
}
