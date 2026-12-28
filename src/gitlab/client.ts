import * as v from "valibot";
import { knownId, type loadConfig } from "../core/config.ts";
import { type Runner, sandboxed } from "../core/remote.ts";
import { clean, mask } from "../core/sanitize.ts";

type Config = ReturnType<typeof loadConfig>;
type Component = Config["gitlab"]["components"][number];
type Options = { run?: Runner; clock?: () => number; now?: () => number };
type Version = { revision: string; links: string[]; note: string };
type Deployment = {
  source: "history";
  component: string;
  revision: string;
  links: string[];
  correction: string;
  environment: string;
  observed_ms: number;
};
type DeploymentHistory = {
  components: Deployment[];
  unrecorded: Record<string, string>;
  notes: Record<string, string>;
};
class Unavailable extends Error {}
const text = v.string();
const blank = v.optional(text, "");
const sha = v.nullish(text);
const deployed = v.array(
  v.object({
    id: v.pipe(v.number(), v.safeInteger(), v.minValue(1)),
    sha: text,
    ref: text,
    status: text,
    environment: v.object({ name: text }),
    deployable: v.nullish(
      v.object({ tag: v.optional(v.boolean(), false), commit: v.nullish(v.object({ title: blank })) }),
    ),
  }),
);
const merges = v.array(
  v.object({
    title: text,
    state: text,
    source_branch: blank,
    merge_commit_sha: sha,
    squash_commit_sha: sha,
    sha,
  }),
);
const digest = /^(?:[a-f0-9]{40}|[a-f0-9]{64})$/;
const undone =
  /revert|roll(?:ed|s|ing)?[ -]?back|known issue|unresolved|(?:\bnot|n['’]t)\s+(?:(?:yet|fully)\s+)?(?:been\s+)?(?:fixed|included|resolved|deployed|done|shipped)\b|\bdeferred(?:\s+(?:to|until|for)\b|[ \t]*(?:[.,:;!)*`\]\n]|$))|still (?:open|wrong|broken|fail)/i;
const encode = (value: string) =>
  encodeURIComponent(value).replace(/[!'()*]/g, (s) => `%${s.charCodeAt(0).toString(16).toUpperCase()}`);
const timeout = "GitLab did not answer in time.";
const errors = new Map([
  ["ETIMEDOUT", timeout],
  ["ENOENT", "glab is missing."],
  ["ENOBUFS", "GitLab sent too much data."],
  ["FAILED", "GitLab request failed. Check the connection, project and sign-in."],
]);
function request(args: string[], ms: number, run: Runner) {
  if (ms <= 0) throw new Unavailable(timeout);
  let data: string;
  try {
    data = run(args, ms);
  } catch (e) {
    throw new Unavailable(errors.get((e as NodeJS.ErrnoException)?.code ?? "") ?? "Cannot run glab.");
  }
  if (Buffer.byteLength(data) > 4 * 1024 * 1024) throw new Unavailable(errors.get("ENOBUFS"));
  return data;
}
type Schema = v.GenericSchema;
function client(target: Component, stop: number, clock: () => number, run: Runner) {
  const prefix = `projects/${encode(target.project)}/`;
  return function get<S extends Schema>(path: string, schema: S): v.InferOutput<S> {
    const reply = request(["api", "--hostname", target.host, prefix + path], stop - clock(), run);
    if (clock() > stop) throw new Unavailable(timeout);
    try {
      return v.parse(schema, JSON.parse(reply));
    } catch {
      throw new Unavailable("GitLab sent an unexpected answer.");
    }
  };
}
function version(revision: string, texts: string[], commits: (string | null | undefined)[]): Version {
  const body = clean(texts.join("\n"));
  if (undone.test(body)) return { revision, links: [], note: "GitLab mentions reverted or unfinished work." };
  const keys = body.match(/(?<![\p{L}\p{N}_])[A-Z][A-Z0-9_]*-[0-9]+(?![\p{L}\p{N}_])/gu) ?? [];
  const links = [
    ...new Set([...commits.filter((c): c is string => !!c && digest.test(c)), ...keys.filter(knownId)]),
  ];
  if (links.length > 100) return { revision, links: [], note: "GitLab lists too many changes to check." };
  return { revision, links, note: links.length ? "" : "GitLab links no ticket or commit." };
}
type Get = ReturnType<typeof client>;
function deployment({ environment }: Component, get: Get): Version {
  const path = `deployments?environment=${encode(environment)}&status=success&order_by=finished_at&sort=desc&per_page=5`;
  const row = get(path, deployed).find(
    (item) => item.status === "success" && item.environment.name === environment,
  );
  if (!row) throw new Unavailable("No successful deployment found.");
  const tagged = row.deployable?.tag && knownId(row.ref) && mask(row.ref) === row.ref;
  if (!tagged && !digest.test(row.sha)) throw new Unavailable("GitLab named no usable version.");
  const revision = tagged ? row.ref : row.sha;
  try {
    const changes = get(`deployments/${row.id}/merge_requests?per_page=100`, merges);
    if (changes.length >= 100) throw new Unavailable("GitLab lists too many changes to check.");
    const shipped = changes.filter((m) => m.state === "merged");
    const texts = [
      row.deployable?.commit?.title ?? "",
      ...shipped.flatMap((m) => [m.title, m.source_branch]),
    ];
    return version(revision, texts, [
      row.sha,
      ...shipped.map((m) => m.merge_commit_sha || m.squash_commit_sha || m.sha),
    ]);
  } catch (e) {
    return { revision, links: [], note: reason(e) };
  }
}
function shippedNotes(description: string) {
  const body = clean(description)
    .replace(/<!--.*?(?:-->|$)/gs, " ")
    .replace(/~~.*?(?:~~|$)/gs, " ");
  const visible: string[] = [];
  let skip = Infinity;
  for (const line of body.split("\n")) {
    const item = line.replace(/^[ \t>]+/, "");
    const indent = line.length - item.length;
    if (!item || indent > skip) continue;
    if (/^(?:[-+*]|[0-9]+[.)])[ \t]+\[[ \t]+\]/.test(item)) skip = indent;
    else {
      skip = Infinity;
      visible.push(line);
    }
  }
  return visible.join("\n");
}
const releases = v.array(
  v.object({
    tag_name: text,
    name: v.nullish(text, ""),
    description: v.nullish(text, ""),
    upcoming_release: v.optional(v.boolean(), false),
    released_at: v.nullish(text),
    commit: v.nullish(v.object({ id: blank, title: blank })),
  }),
);
function release(target: Component, get: Get, observed: number): Version {
  for (let page = 1; page <= 5; page++) {
    const rows = get(`releases?order_by=released_at&sort=desc&per_page=20&page=${page}`, releases);
    for (const row of rows.slice(0, 20)) {
      const { tag_name: tag, released_at: date } = row;
      if (!tag.startsWith(target.release_prefix) || row.upcoming_release) continue;
      if (date != null && (!/(?:Z|[+-]\d\d:\d\d)$/.test(date) || !(Date.parse(date) <= observed))) continue;
      if (!knownId(tag) || mask(tag) !== tag) throw new Unavailable("GitLab named no usable version.");
      return version(
        tag,
        [row.name, shippedNotes(row.description), row.commit?.title ?? ""],
        [row.commit?.id],
      );
    }
    if (rows.length < 20) throw new Unavailable("No matching release found.");
  }
  throw new Unavailable("No matching release in the 100 newest releases.");
}
function reason(e: unknown) {
  return e instanceof Unavailable ? e.message : "Cannot read GitLab versions.";
}
export function fetchVersions(
  cfg: Config,
  { run = sandboxed("glab"), clock = () => performance.now(), now = Date.now }: Options = {},
): DeploymentHistory {
  const end = clock() + cfg.gitlab.timeout_seconds * 1000;
  const result: DeploymentHistory = { components: [], unrecorded: {}, notes: {} };
  for (const [index, target] of cfg.gitlab.components.entries()) {
    const at = clock(),
      stop = at + (end - at) / (cfg.gitlab.components.length - index),
      observed_ms = now();
    const component = target.id;
    try {
      const get = client(target, stop, clock, run);
      const found = target.environment ? deployment(target, get) : release(target, get, observed_ms);
      if (found.note) result.notes[component] = found.note;
      result.components.push({
        source: "history",
        observed_ms,
        environment: cfg.app.base_url,
        component,
        revision: found.revision,
        correction: "",
        links: found.links,
      });
    } catch (e) {
      result.unrecorded[component] = reason(e);
    }
  }
  return result;
}
