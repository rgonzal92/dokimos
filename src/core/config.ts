import { closeSync, fstatSync } from "node:fs";
import { homedir } from "node:os";
import { parse } from "smol-toml";
import * as v from "valibot";
import { unfilled } from "./endpoints.ts";
import { openRegular, readBounded, readRegular, safeFile } from "./files.ts";
import { evidenceText, mask, printable } from "./sanitize.ts";

export class SettingsError extends Error {}
export class InvalidApplicationRevision extends SettingsError {}
export const safeMarkerSelector =
  /^(?:[#.]?[a-zA-Z_][\w-]{0,79}|(?:[a-zA-Z][\w-]{0,30})?\[data-testid="[a-zA-Z0-9_.:-]{1,80}"\])$/;
const hostsHint = "Keep auth_hosts separate from base_url and allowed_hosts";
const route = v.pipe(v.string(), v.regex(/^\/[^?#\s]*$/));
export function knownId(value: string) {
  return /^[a-z\d][a-z\d_.-]{0,63}$/i.test(value) && !/^(unknown|pending|unverified)$/i.test(value);
}
function validRevision(value: string) {
  return !value || (knownId(value) && mask(value) === value);
}

const unique = (values: readonly unknown[]) => new Set(values).size === values.length;
const text = v.string();
const blank = v.optional(text, "");
const list = v.optional(v.array(text), () => []);
const flag = v.optional(v.boolean(), false);
const integer = v.pipe(v.number(), v.safeInteger());
const positive = v.pipe(integer, v.minValue(1));
const required = v.pipe(
  text,
  v.check((s) => !!s.trim()),
);
const helper = v.pipe(
  text,
  v.regex(/^[a-zA-Z_$][a-zA-Z0-9_$*]{0,63}$/),
  v.check((pattern) => pattern.split("*").length <= 2),
);
const startupError = v.union([
  required,
  v.strictObject({
    origin: v.pipe(
      text,
      v.check((s) => /^https?:\/\/[^/?#]+$/.test(s) && !!target(s)),
    ),
    message: required,
  }),
]);
const appSchema = v.strictObject({
  base_url: text,
  allowed_hosts: list,
  auth_hosts: list,
  ignore_noise: list,
  graphql_paths: v.optional(v.array(route), () => []),
  background_operations: v.optional(v.pipe(v.array(helper), v.maxLength(100)), () => []),
  known_startup_errors: v.optional(v.pipe(v.array(startupError), v.maxLength(32)), () => []),
  revision: v.optional(v.pipe(text, v.check(validRevision)), ""),
});
const repo = v.strictObject({
  id: required,
  root: required,
  role: v.picklist(["frontend", "backend", "tests"]),
  openapi_files: v.optional(v.array(required)),
});
const mapLimits = {
  discovery_lookups: [1, 50, 15],
  discovery_excerpts: [1, 30, 10],
  discovery_excerpt_lines: [10, 500, 200],
} as const;
const browserLimits = { settle_timeout_seconds: [2, 30, 10], wait_timeout_seconds: [4, 15, 4] } as const;
type Range = readonly [number, number, number];
function bounded([min, max, fallback]: Range) {
  return v.optional(v.pipe(integer, v.minValue(min), v.maxValue(max)), fallback);
}
const frameRoute = v.strictObject({
  origin: v.pipe(
    text,
    v.check((s) => /^https?:\/\/[^/?#]+$/.test(s) && !!target(s)),
  ),
  paths: v.pipe(
    v.array(route),
    v.minLength(1),
    v.maxLength(128),
    v.check((items) => unique(items)),
  ),
  routes: v.optional(
    v.pipe(
      v.record(route, route),
      v.check((items) => Object.keys(items).length <= 128),
    ),
  ),
  producers: v.optional(
    v.pipe(
      v.record(required, required),
      v.check((items) => Object.keys(items).length <= 32),
    ),
    () => ({}),
  ),
});
export type FrameRoute = v.InferOutput<typeof frameRoute>;
const map = v.strictObject({
  discovery_lookups: bounded(mapLimits.discovery_lookups),
  discovery_excerpts: bounded(mapLimits.discovery_excerpts),
  discovery_excerpt_lines: bounded(mapLimits.discovery_excerpt_lines),
  frame_routes: v.optional(v.pipe(v.array(frameRoute), v.maxLength(32)), () => []),
});
export function changedLimits(value: WorkspaceConfig["map"]) {
  const keys = Object.keys(mapLimits) as (keyof typeof mapLimits)[];
  return keys
    .filter((key) => value[key] !== mapLimits[key][2])
    .map((key) => ` ${key}=${value[key]}`)
    .join("");
}

const piece = String.raw`(?:[#.][a-zA-Z_][\w-]*|\[[a-zA-Z][\w-]*(?:[*^$|~]?="[^"\\\]]*")?\])`;
const compound = String.raw`(?:(?:[a-zA-Z][\w-]*|\*)${piece}*|${piece}+)`;
const selector = v.pipe(
  text,
  v.maxLength(200),
  v.regex(new RegExp(`^${compound}(?:(?: *[>+~] *| +)${compound})*$`)),
);
const browser = v.strictObject({
  settle_timeout_seconds: bounded(browserLimits.settle_timeout_seconds),
  wait_timeout_seconds: bounded(browserLimits.wait_timeout_seconds),
  channel: v.optional(v.picklist(["chrome", "msedge"]), "chrome"),
  executable_path: v.nullish(text, null),
  headless: v.optional(v.boolean(), true),
  shared: flag,
  viewport: v.optional(
    v.strictObject({ width: v.optional(positive, 1280), height: v.optional(positive, 720) }),
    () => ({}),
  ),
  keep_raw_console: flag,
  mask_selectors: v.optional(v.pipe(v.array(selector), v.maxLength(100)), () => []),
});
const label = /[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?/;
const jiraSite = new RegExp(`^https://${label.source}(?:\\.${label.source})+$`);
const jira = v.pipe(
  v.strictObject({
    project_key: blank,
    acceptance_criteria_field: blank,
    trusted_criteria_site: blank,
    trusted_criteria: list,
    allow_attachment_metadata: v.optional(v.boolean()),
    strict_confirmation: flag,
    ticket_timeout_seconds: bounded([1, 300, 90]),
    auth_timeout_seconds: bounded([1, 30, 5]),
  }),
  v.check((config) => {
    const { trusted_criteria_site: site, trusted_criteria: sources, project_key: key } = config;
    if (!sources.length && !site) return true;
    const allowed = new Set(["section"]);
    if (/^customfield_\d+$/.test(config.acceptance_criteria_field))
      allowed.add(config.acceptance_criteria_field);
    return (
      site.length <= 261 &&
      jiraSite.test(site) &&
      /^[A-Z][A-Z0-9_]*$/.test(key) &&
      sources.length > 0 &&
      sources.every((s) => allowed.has(s))
    );
  }),
);
const component = v.pipe(
  v.strictObject({
    id: v.pipe(text, v.check(knownId)),
    host: v.pipe(text, v.regex(/^[a-z0-9][a-z0-9.-]{0,252}(?::\d{1,5})?$/i)),
    project: v.pipe(text, v.regex(/^\w[\w.-]*(?:\/\w[\w.-]*)+$/)),
    environment: blank,
    release_prefix: blank,
  }),
  v.check(({ environment, release_prefix }) => {
    const track = environment || release_prefix;
    return (
      !!environment !== !!release_prefix && track === track.trim() && printable(track) && track.length <= 255
    );
  }),
);
function uniqueIds(list: { id: string }[]) {
  return unique(list.map((item) => item.id));
}
const gitlab = v.strictObject({
  components: v.optional(
    v.pipe(
      v.array(component),
      v.maxLength(8),
      v.check((items) => uniqueIds(items)),
    ),
    () => [],
  ),
  timeout_seconds: bounded([1, 60, 20]),
});
function mergePolicy(pol: v.InferOutput<typeof policy>, s: v.InferOutput<typeof standing> | null) {
  return {
    allow_writes: pol.allow_writes.length ? pol.allow_writes : s ? [...s.allow] : [],
    scope: pol.scope || s?.agency || "",
    role: pol.role || s?.role || "",
  };
}
const optLabel = v.optional(
  v.pipe(
    text,
    v.check((s) => !s || printable(s)),
  ),
  "",
);
const standing = v.pipe(
  v.strictObject({
    agency: v.optional(v.pipe(text, v.check(printable))),
    scope: v.optional(v.pipe(text, v.check(printable))),
    allow: v.pipe(
      v.array(v.picklist(["save", "create", "edit"])),
      v.minLength(1),
      v.check((items) => unique(items)),
    ),
    role: optLabel,
  }),
  v.check(({ agency, scope }) => !!(agency ?? scope) && (!agency || !scope || agency === scope)),
  v.transform(({ agency, scope, allow, role }) => ({ agency: (agency ?? scope) as string, allow, role })),
);
const sensitiveFile = /secret|credential|password|token|private|keyfile|auth|environment/i;
const knowledge = v.strictObject({
  id: v.pipe(text, v.regex(/^[a-zA-Z][a-zA-Z0-9_-]{0,47}$/)),
  repo: text,
  file: v.pipe(
    text,
    v.regex(/^(?:[\w-]+\/)*[\w-]+\.json$/),
    v.check((s) => !sensitiveFile.test(s)),
  ),
  purpose: v.picklist(["requirement"]),
  revision: v.literal(1),
  source_repo: blank,
});
export function pageLabel(value: string) {
  return (
    /^[\p{L}\p{M}\p{N}_.:/-]+(?: [\p{L}\p{M}\p{N}_.:/-]+)*$/u.test(value) &&
    value.length <= 80 &&
    mask(value) === value
  );
}
const startMarkerTuple = v.strictTuple([selector, v.pipe(text, v.check(pageLabel))]);
const startMarker = v.optional(startMarkerTuple);
const reservedMarker = new Set(["path", "account", "role", "agency", "context_markers"]);
const markerKey = v.pipe(
  text,
  v.regex(/^[a-z][a-z0-9_]{0,31}$/),
  v.check((name) => !reservedMarker.has(name)),
);
const contextMarkers = v.optional(
  v.pipe(
    v.record(markerKey, startMarkerTuple),
    v.check((items) => Object.keys(items).length <= 8),
  ),
);
const startCheck = v.pipe(
  v.strictObject({
    path: v.optional(route),
    account: startMarker,
    role: startMarker,
    agency: startMarker,
    context_markers: contextMarkers,
  }),
  v.check(({ account, role, agency, context_markers }) => {
    const extra = Object.values(context_markers ?? {});
    const used = [account, role, agency, ...extra].flatMap((marker) => (marker ? [marker[0]] : []));
    return used.length > 0 && unique(used);
  }),
);
const policy = v.strictObject({
  allow_writes: v.optional(
    v.pipe(
      v.array(v.picklist(["create", "edit", "save", "cleanup_owned"])),
      v.check((items) => unique(items)),
    ),
    () => [],
  ),
  scope: optLabel,
  role: optLabel,
});
const settings = v.pipe(
  v.strictObject({
    target_agency: v.optional(v.pipe(text, v.check(pageLabel))),
    target_scope: v.optional(v.pipe(text, v.check(pageLabel))),
    knowledge: v.optional(
      v.pipe(
        v.array(knowledge),
        v.maxLength(200),
        v.check((items) => uniqueIds(items)),
      ),
      () => [],
    ),
    app: appSchema,
    browser: v.optional(browser, () => ({})),
    jira: v.optional(jira, () => ({})),
    gitlab: v.optional(gitlab, () => ({})),
    repos: v.optional(v.array(repo), () => []),
    standing_approval: v.nullish(standing, null),
    policy: v.optional(policy, () => ({})),
    start_check: v.nullish(startCheck, null),
    map: v.optional(map, () => ({})),
  }),
  v.check(
    ({ target_agency, target_scope }) => !target_agency || !target_scope || target_agency === target_scope,
  ),
  v.transform(({ target_agency, target_scope, standing_approval, policy: pol, ...rest }) => ({
    ...rest,
    target_agency: target_agency ?? target_scope,
    standing_approval,
    policy: mergePolicy(pol, standing_approval),
  })),
);
type WorkspaceConfig = v.InferOutput<typeof settings>;

const location = "in .dokimos/config.toml.";
function freeze(value: unknown) {
  if (!value || typeof value !== "object") return;
  for (const item of Object.values(value)) freeze(item);
  Object.freeze(value);
}
function decode(raw: Buffer, diagnose: boolean) {
  let data: unknown;
  try {
    data = parse(new TextDecoder("utf-8", { fatal: true }).decode(raw));
  } catch {
    throw new SettingsError(`Check settings ${location} Compare with the example in /dokimos:setup.`);
  }
  const result = v.safeParse(settings, data);
  if (!result.success) throw validationError(result.issues, diagnose);
  const cfg = result.output;
  validateApp(cfg.app);
  const opening = cfg.start_check?.path;
  if (opening && !startPage(cfg.app, opening)) throw problem("Check settings in start_check");
  if (cfg.map.frame_routes.some((fr) => !allowed(cfg.app, fr.origin)))
    throw problem("Check settings in map.frame_routes");
  if (!uniqueIds(cfg.repos))
    throw new SettingsError(`Duplicate repository ID. Choose unique IDs ${location}`);
  const ids = new Set(cfg.repos.map((r) => r.id));
  if (cfg.knowledge.some((k) => !ids.has(k.repo))) throw problem("Check settings in knowledge");
  freeze(cfg);
  return cfg;
}
function signature(fd: number) {
  const { dev, ino, mtimeNs, ctimeNs, size, mode, uid, nlink } = fstatSync(fd, { bigint: true });
  return [dev, ino, mtimeNs, ctimeNs, size, mode, uid, nlink].join(":");
}
let cached: { key: string; cfg: WorkspaceConfig } | undefined;
export function loadConfig(
  path = ".dokimos/config.toml",
  options: { safe?: boolean; diagnose?: boolean } = {},
) {
  const fd = openRegular(path);
  try {
    const key = signature(fd);
    const info = fstatSync(fd);
    if (options.safe && !safeFile(info, { private: false })) throw new SettingsError("Unsafe settings file.");
    if (info.size > 1_048_576)
      throw new SettingsError("Settings file too large. Keep .dokimos/config.toml within 1 MiB.");
    const cfg = key === cached?.key ? cached.cfg : decode(readBounded(fd, info.size), !!options.diagnose);
    if (key !== signature(fd)) throw new SettingsError("Settings changed during read. Try again.");
    cached = { key, cfg };
    return cfg;
  } finally {
    closeSync(fd);
  }
}
function problem(hint = "Check settings") {
  return new SettingsError(`${hint} ${location} Compare with the example in /dokimos:setup.`);
}
type App = WorkspaceConfig["app"];
type Host = { hostname: string; port: string };
function target(value: string) {
  const raw = /^https?:\/\/([^/?#]+)/i.exec(value)?.[1];
  if (!raw || /[%@]/.test(raw) || raw.endsWith(":") || /[\\\s\p{Cc}]/u.test(value)) return null;
  const url = URL.parse(value);
  return url?.hostname && url.port !== "0" ? url : null;
}
function parseHost(value: string): Host | null {
  if (/[/?#]/.test(value)) return null;
  const url = target(`https://${value}`);
  if (!url) return null;
  return { hostname: url.hostname, port: url.port || (/:\d+$/.test(value) ? "443" : "") };
}
function matchesHost(host: Host, rules: readonly string[]) {
  return rules.some((rule) => {
    const other = parseHost(rule);
    return other?.hostname === host.hostname && (!host.port || !other.port || host.port === other.port);
  });
}
function address(url: URL) {
  return { hostname: url.hostname, port: url.port || (url.protocol === "https:" ? "443" : "80") };
}

export function applicationBase(value: string) {
  return /[?#@]/.test(value) ? null : target(value);
}
function validateApp(app: App) {
  const base = applicationBase(app.base_url);
  const hosts = [...app.allowed_hosts, ...app.auth_hosts];
  if (!base || !hosts.every(parseHost)) throw problem("Check settings in app");
  if (
    matchesHost(address(base), app.auth_hosts) ||
    app.allowed_hosts.some((rule) => {
      const host = parseHost(rule);
      return host && matchesHost(host, app.auth_hosts);
    })
  )
    throw problem(hostsHint);
}

const revisionHint = "Set app.revision to a known, non-sensitive application revision ID";
export function isProductionUrl(url: string) {
  try {
    const { hostname, pathname } = new URL(url);
    const host = hostname.toLowerCase();
    if (/(?:^|\.)(?:staging|stage|dev|sandbox|qa|uat|preview|local|localhost)(?:\.|$)/.test(host))
      return false;
    return /(?:^|[.-])prod(?:uction)?(?:$|[.-])/.test(host) || /^\/prod(?:uction)?(?:\/|$)/i.test(pathname);
  } catch {
    return /(?:^|[./-])prod(?:uction)?(?:$|[./-])/i.test(url);
  }
}

function signingIn(app: App, value: string) {
  const url = target(value);
  return !!url && matchesHost(address(url), app.auth_hosts);
}

export function allowed(app: App, value: string, baseOnly = false) {
  const url = target(value);
  if (!url || matchesHost(address(url), app.auth_hosts)) return false;
  return (
    url.origin === new URL(app.base_url).origin || (!baseOnly && matchesHost(address(url), app.allowed_hosts))
  );
}

export function signInUrl(app: App, value: string) {
  const login = /\/(?:log|sign)[-_]?(?:in|out)(?:\/|$)/i;
  return signingIn(app, value) || (allowed(app, value) && login.test(new URL(value).pathname));
}

function startPage(app: App, path: string) {
  const url = new URL(path, app.base_url).href;
  return allowed(app, url) && !signInUrl(app, url) && !unfilled(path);
}

function hintFor(issue: v.BaseIssue<unknown>, diagnose: boolean) {
  const section = issue.path?.[0]?.key;
  const name = issue.path?.[1]?.key;
  const sections = settings.pipe[0].entries;
  if (typeof section !== "string" || !Object.hasOwn(sections, section)) {
    return diagnose ? new SettingsError(`Check unknown sections or keys ${location}`) : problem();
  }
  if (section === "app" && name === "revision")
    return new InvalidApplicationRevision(`${revisionHint} ${location}`);
  const limits: Record<string, Range> =
    section === "map" ? mapLimits : section === "browser" ? browserLimits : {};
  if (typeof name === "string" && Object.hasOwn(limits, name)) {
    const limit = limits[name];
    if (limit)
      return new SettingsError(`Set ${name} to a whole number from ${limit[0]} to ${limit[1]} ${location}`);
  }
  return problem(`Check settings in ${section}`);
}

function validationError(issues: [v.BaseIssue<unknown>, ...v.BaseIssue<unknown>[]], diagnose: boolean) {
  if (!diagnose) return hintFor(issues[0], false);
  const hints = new Map<unknown, string>();
  for (const issue of issues) {
    const key = issue.path?.[0]?.key;
    if (!hints.has(key)) hints.set(key, hintFor(issue, true).message);
  }
  return new SettingsError([...hints.values()].join("\n"));
}

type SourceLine = { file: string; line: number; text: string };
export function currentSourceLine(
  { file, line, text }: SourceLine,
  repos: WorkspaceConfig["repos"],
  check?: (source: string) => boolean,
) {
  if ([file, text].some((item) => item.length > 2000 || !printable(item) || evidenceText(item) !== item))
    return null;
  const [key, path, ...extra] = file.split(":");
  if (!path || extra.length || !/^(?:[\w-]+\/)*[\w-][\w.-]*\.[jt]sx?$/.test(path) || sensitiveFile.test(path))
    return null;
  if (!Number.isInteger(line) || line < 1 || line > 100000 || /^(?:\/\/|\/\*|\*)/.test(text)) return null;
  const root = repos.find((repo) => repo.id === key && repo.role === "frontend")?.root;
  if (!root) return null;
  try {
    const folder = root.replace(/^~(?=\/|$)/, () => homedir());
    const raw = readRegular(`${folder}/${path}`, { limit: 1024 * 1024, private: false });
    const source = new TextDecoder("utf-8", { fatal: true }).decode(raw);
    const actual = source
      .split(/\r\n?|\n/, line)
      [line - 1]?.trim()
      .replace(/\s+/g, " ");
    return actual === text && (!check || check(source));
  } catch {
    return false;
  }
}
