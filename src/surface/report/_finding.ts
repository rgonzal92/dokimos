import { hash } from "node:crypto";
import { realpathSync } from "node:fs";
import { join } from "node:path";
import { readAllowlist } from "../../core/files.ts";
import { ensure } from "../../core/report/index.ts";
import { capLines, fence } from "../../core/sanitize.ts";
import { connectLedger, connectMap } from "../../store/db.ts";
import {
  addFinding,
  findingDetail,
  listFindings,
  openFindingsForPage,
  recordFailure,
  searchFindings,
  verifyFinding,
} from "../../store/findings.ts";
import { environment } from "../../store/report-admission.ts";
import { evidenceSource } from "../../store/report-evidence.ts";

type Store = Parameters<typeof addFinding>[0];
type Options = Record<string, string | undefined>;
function flags(args: string[], names: string) {
  const parsed: Options = {};
  for (let i = 0; i < args.length; i += 2) {
    const key = args[i] ?? "",
      value = args[i + 1];
    ensure(
      key?.startsWith("--") && value !== undefined && names.split(" ").includes(key.slice(2)),
      "Use the documented Finding options.",
    );
    const field = key.slice(2);
    ensure(!Object.hasOwn(parsed, field), "Use each Finding option once.");
    parsed[field] = value;
  }
  return parsed;
}
function add(store: Store, workspace: string, options: Options) {
  const {
    batch,
    trigger = "",
    dependency = "",
    route,
    title,
    symptom,
    severity,
    ticket,
    endpoint,
    screenshot,
  } = options;
  const status = options["http-status"];
  ensure(route && title && symptom, "Supply a route, title and symptom.");
  const data = {
    route,
    title,
    symptom,
    severity,
    ticket_key: ticket,
    endpoint,
    http_status: status === undefined ? null : Number(status),
    screenshot_path: screenshot,
  };
  if (batch)
    return recordFailure(
      store,
      data,
      { batch, trigger, dependency },
      evidenceSource(store.ledger, workspace).read,
    ).finding_id;
  ensure(batch === undefined && !trigger && !dependency, "Supply a final batch ID for a linked failure.");
  return addFinding(store, data);
}
function verify(store: Store, workspace: string, key: string, o: Options) {
  const { run, trigger, dependency = "" } = o;
  ensure(run && trigger, "Use one verification run and the original trigger.");
  const source = evidenceSource(store.ledger, workspace);
  const approvals = new Set<string>();
  let confirmed: Set<string> | undefined;
  try {
    confirmed = readAllowlist("requirements.allow");
  } catch {
    confirmed = undefined;
  }
  const result = verifyFinding(
    store,
    key,
    {
      run,
      trigger,
      dependency,
      environment: environment(workspace).app.base_url,
      equivalent(old, check) {
        const digest = hash(
          "sha256",
          JSON.stringify(["equivalent", realpathSync(workspace), key, old.digest, check.digest]),
        );
        if (confirmed?.has(digest)) return true;
        approvals.add(
          `Compare ${old.batch} with ${check.batch}. Only for equivalent wording, personally confirm in requirements.allow ${digest}`,
        );
        return false;
      },
    },
    source,
  );
  const { status, covered, missing, exercised } = result;
  const paths = (items: string[]) => items.join(", ") || "none";
  return fence(
    `${key} ${status}\nExercised ${paths(exercised)}\nCovered ${covered.length}/${covered.length + missing.length} · ${paths(covered)}\nRemaining ${paths(missing)}${missing.length && approvals.size ? `\n${[...approvals].slice(0, 5).join("\n")}` : ""}`,
  );
}
function list(store: Store, page: number, o: Options) {
  ensure(o.search === undefined || o.route === undefined, "Filter by route or search.");
  const offset = 20 * (page - 1);
  const rows =
    o.search !== undefined
      ? searchFindings(store, o.search, 21, offset)
      : o.route !== undefined
        ? openFindingsForPage(store, o.route, 21, offset)
        : listFindings(store, 21, offset);
  const items = rows.slice(0, 20).map((r) =>
    capLines([r.finding_id, r.status, r.severity, r.route, r.title].join(" ").replace(/\s+/g, " "), {
      maxChars: 299,
    }),
  );
  return { items, more: rows.length > 20 };
}
function show(store: Store, workspace: string, key: string, page: number) {
  const source = evidenceSource(store.ledger, workspace);
  const detail = findingDetail(store, key, source.read, { offset: (page - 1) * 5 });
  ensure(detail, "Finding unavailable.");
  const items = [detail.states.join(" → "), capLines(JSON.stringify(detail.fields), { maxChars: 900 })];
  for (const { proof, batch, route, verified, trigger, dependency } of detail.sightings) {
    const label = [batch, route, verified ? "Correction" : "Failure", trigger, dependency];
    const p = proof
      ? [
          proof.case,
          proof.revision,
          proof.record,
          proof.source,
          proof.ticket,
          proof.screenshot,
          proof.conditions,
          proof.checkpoint,
          proof.expected,
          proof.actual,
        ]
      : ["Evidence unavailable or changed"];
    items.push(capLines([...label, ...p].join(" · "), { maxChars: 990 }));
  }
  return { items, more: detail.more };
}
function dispatch(store: Store, workspace: string, args: string[]) {
  const [verb, key, ...rest] = args;
  if (verb === "add")
    return add(
      store,
      workspace,
      flags(
        args.slice(1),
        "route title symptom severity ticket endpoint http-status screenshot batch trigger dependency",
      ),
    );
  ensure(verb === "list" || (key && /^[a-f0-9]{16}$/.test(key)), "Check the Finding ID.");
  if (verb === "verify" && key) return verify(store, workspace, key, flags(rest, "run trigger dependency"));
  ensure(verb === "list" || verb === "show", "Use finding add, list, show or verify.");
  const options = verb === "list" ? flags(args.slice(1), "page route search") : flags(rest, "page");
  const page = Number(options.page ?? 1);
  ensure(
    Number.isSafeInteger(page * 20) && page >= 1 && Number.isInteger(page),
    "Use a positive result page.",
  );
  const { items, more } =
    verb === "list" ? list(store, page, options) : show(store, workspace, key ?? "", page);
  return (
    (items.length ? fence(items.join("\n")) : "No findings.") +
    (more ? `\nContinue with the same command and --page ${page + 1}` : "")
  );
}
export async function finding(args: string[], _input: string, workspace = process.cwd()) {
  const map = connectMap(join(workspace, ".dokimos/map.db"));
  try {
    const ledger = connectLedger(join(workspace, ".dokimos/ledger.db"));
    try {
      return dispatch({ map, ledger }, workspace, args);
    } finally {
      ledger.close();
    }
  } finally {
    map.close();
  }
}
