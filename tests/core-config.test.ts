import {
  appendFileSync,
  chmodSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, expect, test } from "vitest";
import {
  allowed,
  changedLimits,
  currentSourceLine,
  InvalidApplicationRevision,
  isProductionUrl,
  loadConfig,
  signInUrl,
} from "../src/core/config.ts";
import { publicApi } from "../src/core/endpoints.ts";

let workspace: string;
let file: string;
const app = '[app]\nbase_url="https://app.example.test"\n';
const repo = '[[repos]]\nid="web"\nroot="."\nrole="frontend"\n';
beforeEach(() => {
  workspace = mkdtempSync(join(tmpdir(), "dokimos-config-"));
  file = join(workspace, "config.toml");
});
afterEach(() => {
  rmSync(workspace, { recursive: true });
});

function load(extra: string, diagnose = false) {
  writeFileSync(file, app + extra, { mode: 0o600 });
  return loadConfig(file, { diagnose });
}

test("load the shipped template, apply defaults, and reject stale or linked settings", () => {
  const cfg = loadConfig("config.example.toml");
  expect(cfg.browser).toMatchObject({
    channel: "chrome",
    headless: true,
    shared: false,
    viewport: { width: 1280, height: 720 },
  });
  expect(cfg.jira).toMatchObject({ ticket_timeout_seconds: 90, auth_timeout_seconds: 5 });
  expect(cfg.app.base_url).toBe("https://app.example.test");
  const uncommented = readFileSync("config.example.toml", "utf8")
    .replace(/^# (?=\[|[a-z_]+ = |"\/)/gm, "")
    .replace("allowed_hosts = []", 'allowed_hosts = ["module.example.test"]');
  writeFileSync(file, uncommented, { mode: 0o600 });
  expect(loadConfig(file)).toMatchObject({
    target_scope: "Acme East",
    map: { frame_routes: [{ origin: "https://module.example.test" }] },
    knowledge: [{ id: "R1", purpose: "requirement" }],
    policy: { allow_writes: ["create", "edit", "save", "cleanup_owned"] },
  });
  const saved = load(repo);
  expect(loadConfig(file)).toBe(saved);
  expect(saved.repos[0]?.role).toBe("frontend");
  expect(() => load(repo + repo)).toThrow(/Duplicate repository ID/);
  load(repo);
  appendFileSync(file, "#".repeat(1024 * 1024));
  expect(() => loadConfig(file)).toThrow(/too large/);
  symlinkSync(file, join(workspace, "link"));
  expect(() => loadConfig(join(workspace, "link"))).toThrow(/ELOOP/);
});

test.each([
  'base_url = "file:///tmp"',
  'base_url = "https://user:pw@example.test"',
  'base_url = "https://app.example.test"\nallowed_hosts = ["example.test/path"]',
  'base_url = "https://app.example.test"\n[browser]\nviewport = {height = -1}',
  'base_url = "https://app.example.test"\nunknown = true',
  'base_url = "https://app.example.test"\nbackground_operations = ["Poll*Alerts*"]',
  'base_url = "https://app.example.test"\n[browser]\nmask_selectors = ["a,,b"]',
  'base_url = "https://app.example.test"\n[start_check]\npath = "/home"',
  'base_url = "https://app.example.test"\n[start_check]\nrole = ["#role"]',
  'base_url = "https://app.example.test"\n[start_check]\nrole = ["#role", "Viewer "]',
  'base_url = "https://app.example.test"\n[start_check]\nrole = ["#top", "Viewer"]\nagency = ["#top", "North"]',
  'base_url = "https://app.example.test"\n[start_check]\npath = "/home/:id"\nrole = ["#role", "Viewer"]',
  'base_url = "https://app.example.test"\n[start_check]\npath = "//other.example.test/"\nrole = ["#role", "Viewer"]',
  'base_url = "https://app.example.test"\n[start_check]\npath = "/login"\nrole = ["#role", "Viewer"]',
  'base_url = "https://app.example.test"\n[start_check]\npath = "/account/log_in"\nrole = ["#role", "Viewer"]',
  'base_url = "https://app.example.test"\n[browser]\nmask_selectors = [".card >"]',
  'base_url = "https://app.example.test"\n[browser]\nmask_selectors = ["[data-id=7]"]',
  'base_url = "https://app.example.test"\nbackground_operations = ["query { me }"]',
] as const)("reject invalid app or browser settings %s", (invalid) => {
  writeFileSync(file, `[app]\n${invalid}`);
  expect(() => loadConfig(file)).toThrow(/Check settings in/);
});

test.each(["Secretary", "Gérant"])("accepts a visible role and opaque build revisions for %s", (role) => {
  for (const revision of ["1234567", "a9".repeat(20)]) {
    const config = load(`revision="${revision}"\n[start_check]\nrole=["#role","${role}"]`);
    expect(config.app.revision).toBe(revision);
    expect(config.start_check?.role).toEqual(["#role", role]);
  }
});

test("simple mask selectors are accepted", () => {
  const mask_selectors = [".customer-name", "#ssn", "td[data-col='x']", 'section > [data-kind^="pii"] *'];
  expect(() => load(`[browser]\nmask_selectors=${JSON.stringify(mask_selectors)}`)).toThrow();
  const valid = mask_selectors.filter((s) => !s.includes("'"));
  expect(load(`[browser]\nmask_selectors=${JSON.stringify(valid)}`).browser.mask_selectors).toEqual(valid);
});

const hosts = 'allowed_hosts=["cdn.example.test:443"]\nauth_hosts=["login.example.test:443"]';
test("sign-in and application origins stay separate, including implied default ports", () => {
  const target = load(hosts).app;
  for (const url of ["https://app.example.test:443/page", "https://cdn.example.test/!"])
    expect(allowed(target, url)).toBe(true);
  for (const url of [
    "https://app.example.test:9000",
    "https://app.example.test.evil.test",
    "https://app.example.test\\page",
    "https://app.example.test/a b",
    "http://app.example.test",
    "https://user@app.example.test/",
    "ftp://cdn.example.test/",
    "https://[invalid",
    "https://login.example.test:0",
    "https://login.example.test:",
    "https://login.example.test:65536",
    "https://login.example.test:bad",
    "https://login.example.test/\n",
    "https://cdn.example.test:8443",
  ]) {
    expect(allowed(target, url), url).toBe(false);
    expect(signInUrl(target, url)).toBe(false);
  }
  expect(signInUrl(target, "https://login.example.test/")).toBe(true);
  expect(signInUrl(target, "https://cdn.example.test/sign-in")).toBe(true);
  expect(signInUrl(target, "https://app.example.test/?next=/login")).toBe(false);
  expect(allowed(target, "https://cdn.example.test/", true)).toBe(false);
  expect(allowed(target, "https://login.example.test/")).toBe(false);
  expect(() => load('auth_hosts=["app.example.test:443"]')).toThrow(/Keep auth_hosts separate/);
  expect(() => load('auth_hosts=["other.test"]\nallowed_hosts=["other.test"]')).toThrow(
    /Keep auth_hosts separate/,
  );
});

test("application URLs require a complete sign-in or sign-out path segment", () => {
  const target = load(hosts).app;
  for (const path of [
    "LoG-In/next",
    "log_in",
    "login",
    "sign_in",
    "signin",
    "log-out",
    "logout",
    "log_out",
    "sign-out",
    "signout",
    "sign_out",
  ])
    expect(signInUrl(target, `https://app.example.test/account/${path}`), path).toBe(true);
  for (const path of ["log-ins", "log_in_help", "catalog-in", "log--in", "?next=/log-in", "#/log_in"])
    expect(signInUrl(target, `https://app.example.test/${path}`), path).toBe(false);
  expect(signInUrl(target, "https://cdn.example.test/log-in")).toBe(true);
  expect(signInUrl(target, "https://cdn.example.test:8443/log-in")).toBe(false);
  expect(signInUrl(target, "https://login.example.test/session")).toBe(true);
});

test("reject unverified and private revisions without echoing the value", () => {
  for (const revision of ["pending", "UNKNOWN", "with spaces", `ghp_${"x".repeat(22)}`, "a".repeat(65), 3]) {
    const read = () => load(`revision=${JSON.stringify(revision)}`);
    expect(read).toThrow(InvalidApplicationRevision);
    expect(read).toThrow(/Set app\.revision to a known, non-sensitive/);
    expect(read).not.toThrow(JSON.stringify(revision));
  }
});

test.each([
  ["map", "discovery_lookups", 1, 50],
  ["map", "discovery_excerpts", 1, 30],
  ["map", "discovery_excerpt_lines", 10, 500],
  ["browser", "settle_timeout_seconds", 2, 30],
  ["browser", "wait_timeout_seconds", 4, 15],
] as const)("%s.%s allows whole numbers in a fixed range", (section, name, low, high) => {
  const read = (value: string | number) => load(`[${section}]\n${name}=${value}`);
  for (const value of [low, high]) expect(read(value)[section]).toMatchObject({ [name]: value });
  for (const bad of [low - 1, high + 1, -98765, '"secret-42"', "true", "[7]"]) {
    expect(() => read(bad)).toThrow(`Set ${name} to a whole number from ${low} to ${high} in`);
    expect(() => read(bad)).not.toThrow(/secret|98765|true|bool|str/);
  }
});

test("diagnostics reveal approved section and limit names only", () => {
  expect(changedLimits(load("").map)).toBe("");
  expect(changedLimits(load("[map]\ndiscovery_lookups=21").map)).toBe(" discovery_lookups=21");
  const check = () =>
    load('[browser]\nsecret_marker=1\n[jira]\nauth_timeout_seconds=97\n[map]\nframe_routes=["bad"]', true);
  expect(check).toThrow(/browser[\s\S]*jira[\s\S]*map/);
  expect(check).not.toThrow(/97|secret_marker/);
  expect(() => load("[[private]]\nsecret_marker=1", true)).toThrow(/unknown sections or keys/);
});

test.each([
  "auth_timeout_seconds=31",
  "auth_timeout_seconds=true",
  "ticket_timeout_seconds=0",
  "ticket_timeout_seconds=301",
  'ticket_timeout_seconds="60"',
])("reject invalid Jira deadline %s", (bad) => {
  expect(() => load(`[jira]\n${bad}`)).toThrow(/Check settings in jira/);
});

test("limit Standing Approval to the configured Agency and permitted routine changes", () => {
  const rule = (agency: string, allow: string) =>
    load(`[standing_approval]\nagency="${agency}"\nallow=${allow}\n`);
  expect(load("").standing_approval).toBeNull();
  expect(rule("Staging North", '["create"]').standing_approval).toEqual({
    agency: "Staging North",
    allow: ["create"],
    role: "",
  });
  expect(load('[standing_approval]\nscope="Clinic East"\nallow=["edit"]\n').standing_approval).toEqual({
    agency: "Clinic East",
    allow: ["edit"],
    role: "",
  });
  expect(() => load('[standing_approval]\nagency="North"\nscope="South"\nallow=["edit"]\n')).toThrow(
    /standing_approval/,
  );
  for (const bad of [
    '["delete"]',
    '["save","send"]',
    "[]",
    '["save","save"]',
    '["save"]\nrole=" "',
    '["save"]\nexpires="never"',
  ])
    expect(() => rule("Staging", bad)).toThrow(/standing_approval in \.dokimos/);
  expect(() => rule("  ", '["save"]')).toThrow(/standing_approval/);
});

test("accept generic target_scope and start_check.context_markers aliases while preserving uniqueness", () => {
  writeFileSync(file, `target_scope="Clinic East"\n${app}`, { mode: 0o600 });
  expect(loadConfig(file).target_scope).toBe("Clinic East");
  writeFileSync(file, `target_agency="North"\ntarget_scope="South"\n${app}`, { mode: 0o600 });
  expect(() => loadConfig(file)).toThrow(/Check settings/);
  const cfg = load(
    '[start_check]\npath="/home"\nrole=["#role","Nurse"]\n[start_check.context_markers]\nclinic=["#clinic","Clinic East"]\nregion=["#region","West"]\n',
  );
  expect(cfg.start_check).toEqual({
    path: "/home",
    role: ["#role", "Nurse"],
    context_markers: { clinic: ["#clinic", "Clinic East"], region: ["#region", "West"] },
  });
  expect(
    load('[start_check.context_markers]\nenvironment=["#env","Staging"]\n').start_check?.context_markers,
  ).toEqual({ environment: ["#env", "Staging"] });
  for (const bad of [
    '[start_check]\nrole=["#same","Nurse"]\n[start_check.context_markers]\nclinic=["#same","East"]\n',
    '[start_check.context_markers]\nrole=["#r","Nurse"]\n',
    '[start_check.context_markers]\n"Bad-Key"=["#x","West"]\n',
  ]) {
    expect(() => load(bad), bad).toThrow(/Check settings/);
  }
});

test("isProductionUrl and publicApi handle non-prod production-domain names and versioned API paths", () => {
  expect(isProductionUrl("https://staging.film-production.test")).toBe(false);
  expect(isProductionUrl("https://stage.example.test")).toBe(false);
  expect(isProductionUrl("http://127.0.0.1:5173")).toBe(false);
  expect(isProductionUrl("https://prod.example.test")).toBe(true);
  expect(isProductionUrl("https://api-production.example.test")).toBe(true);
  expect(isProductionUrl("https://app.example.test/production/orders")).toBe(true);
  expect(publicApi({ method: "POST", path: "/api/v1/orders/:id", status: 201, requires: "status" })).toBe(
    true,
  );
  expect(publicApi({ method: "POST", path: "/orders/12345", status: 200, requires: "status" })).toBe(false);
});

test("unified [policy] supports scope and role constraints and normalizes legacy [standing_approval]", () => {
  const direct = load(
    '[policy]\nallow_writes=["create","save","cleanup_owned"]\nscope="Clinic East"\nrole="Nurse"\n',
  );
  expect(direct.policy).toEqual({
    allow_writes: ["create", "save", "cleanup_owned"],
    scope: "Clinic East",
    role: "Nurse",
  });
  const legacy = load('[standing_approval]\nagency="North"\nrole="Manager"\nallow=["save"]\n');
  expect(legacy.policy).toEqual({
    allow_writes: ["save"],
    scope: "North",
    role: "Manager",
  });
});

test("declarative map.frame_routes validates allowed origins, paths, and producers", () => {
  const valid =
    '[[map.frame_routes]]\norigin="https://app.example.test"\npaths=["/edit","/items/:id"]\n[map.frame_routes.producers]\nquota="data.ts#load"\n';
  expect(load(valid).map.frame_routes).toEqual([
    {
      origin: "https://app.example.test",
      paths: ["/edit", "/items/:id"],
      producers: { quota: "data.ts#load" },
    },
  ]);
  expect(load("").map.frame_routes).toEqual([]);
  for (const bad of [
    valid.replace("https://app.example.test", "https://elsewhere.test"),
    valid.replace('["/edit","/items/:id"]', "[]"),
    valid.replace('["/edit","/items/:id"]', '["/edit","/edit"]'),
  ]) {
    expect(() => load(bad)).toThrow(/Check settings in/);
  }
  chmodSync(file, 0o666);
  expect(() => loadConfig(file, { safe: true })).toThrow(/Unsafe/);
});

test("only trust a verified Jira project, site and known acceptance sources", () => {
  const jira =
    '[jira]\nproject_key="APP"\nacceptance_criteria_field="customfield_22"\ntrusted_criteria_site="https://jira.example.test"\ntrusted_criteria=["section","customfield_22"]\nstrict_confirmation=true';
  expect(load(jira).jira.strict_confirmation).toBe(true);
  expect(load("").jira.trusted_criteria).toEqual([]);
  for (const bad of [
    jira.replace("APP", "app"),
    jira.replace("https", "http"),
    jira.replace("customfield_22", "other"),
    jira.replace("section", "description"),
  ]) {
    expect(() => load(bad)).toThrow(/jira/);
  }
});

test("accept one GitLab environment or release prefix for each unique component", () => {
  const target =
    '[[gitlab.components]]\nid="web"\nhost="gitlab.example.test"\nproject="team/web"\nenvironment="staging"\n';
  expect(load(target).gitlab.components[0]).toMatchObject({
    id: "web",
    environment: "staging",
    release_prefix: "",
  });
  expect(load(target.replace("environment", "release_prefix")).gitlab.components[0]?.release_prefix).toBe(
    "staging",
  );
  for (const bad of [
    target + target,
    `${target}release_prefix="v"`,
    `${target}token="private"`,
    target.replace("staging", " "),
    target.replace('"web"', '"unknown"'),
    target.replace("team/web", "team/../web"),
    target.replace("gitlab.example.test", "--help"),
  ])
    expect(() => load(bad)).toThrow(/Check settings in gitlab/);
});

test("knowledge declarations refer to configured repositories and ordinary files only", () => {
  const item = '[[knowledge]]\nid="K1"\nrepo="web"\nfile="rules.json"\npurpose="requirement"\nrevision=1\n';
  expect(load(repo + item).knowledge[0]?.purpose).toBe("requirement");
  for (const path of ["SECRET.json", "Tokens.json", "app/Auth.json", "PRIVATE.json", "../rules.json"])
    expect(() => load(repo + item.replace("rules.json", path))).toThrow(/knowledge/);
  expect(() => load(item)).toThrow(/knowledge/);
  expect(() => load(repo + item + item)).toThrow(/knowledge/);
});
test("a citation must match a current verified frontend line", () => {
  const repos = load(repo.replace('root="."', `root="${workspace}"`)).repos;
  const line = { file: "web:page.tsx", line: 2, text: "<p>Total</p>" };
  writeFileSync(join(workspace, "page.tsx"), "// checkout\n   <p>Total</p>\n");
  expect(currentSourceLine(line, repos)).toBe(true);
  expect(currentSourceLine(line, repos, (source) => source.includes("pending"))).toBe(false);
  expect(currentSourceLine({ ...line, line: 3 }, repos)).toBe(false);
  for (const file of ["web:auth.tsx", "web:../page.tsx", "web:.page.tsx", "api:page.tsx"])
    expect(currentSourceLine({ ...line, file }, repos)).toBeNull();
  expect(currentSourceLine({ ...line, text: "password=oops" }, repos)).toBeNull();
});
