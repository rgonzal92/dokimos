import { hash } from "node:crypto";
import type { loadConfig } from "../core/config.ts";
import { readAllowlist } from "../core/files.ts";
import { type AcliCode, installed, type Runner, sandboxed } from "../core/remote.ts";
import { fence } from "../core/sanitize.ts";
export type Jira = ReturnType<typeof loadConfig>["jira"];
export const field = /^customfield_\d+$/;
export const ticketPattern = /^[A-Z][A-Z0-9_]*-[0-9]+$/;
export function ticketKey(target: string, jira: Pick<Jira, "project_key">) {
  if (/^\d+$/.test(target)) {
    if (!jira.project_key) throw new Error("Set jira.project_key or supply the full key.");
    target = `${jira.project_key}-${target}`;
  }
  const key = target.toUpperCase();
  return ticketPattern.test(key) ? key : "";
}
export function object(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === "object" && !Array.isArray(value);
}
export function origin(doc: Record<string, unknown>, key: string) {
  const { self, fields } = doc;
  if (!key || doc.key !== key || typeof self !== "string" || !object(fields)) return "";
  const project = fields.project === undefined ? {} : fields.project;
  if (!object(project) || ("key" in project && project.key !== key.split("-")[0])) return "";
  const [, site, id] = /^https:\/\/([A-Za-z0-9.-]+)\/rest\/api\/[23]\/issue\/([A-Z0-9_-]+)$/.exec(self) ?? [];
  if (site && id && (id === key || (/^\d+$/.test(id) && id === doc.id)))
    return verifiedSite(site.toLowerCase());
  return "";
}
export function grants() {
  try {
    return { hashes: readAllowlist("jira.allow"), problem: "" };
  } catch (e) {
    return {
      hashes: new Set<string>(),
      problem:
        (e as NodeJS.ErrnoException).code === "ENOENT"
          ? "jira.allow is missing"
          : "jira.allow could not be read safely",
    };
  }
}
export function hasGrant(hashes: Set<string>, site: string, project: string, source: string) {
  return hashes.has(hash("sha256", `jira ${site} ${project} ${source}`));
}
export function criteriaConfigured(key: string, jira: Jira) {
  return (
    (jira.trusted_criteria.length > 0 && jira.project_key === key.split("-")[0]) || grants().hashes.size > 0
  );
}
const reasons: Record<AcliCode, string> = {
  ACLI_SANDBOX: "sandbox startup failed",
  ACLI_READONLY: "read-only filesystem",
  ACLI_KEYRING: "keyring unavailable",
  ACLI_AUTH: "authorization failed",
  ACLI_NETWORK: "network failure",
  ACLI_FAILED: "command failed",
};
export function call(args: string[], seconds: number, run = sandboxed("acli")) {
  try {
    const raw = run(args, seconds * 1000);
    return Buffer.byteLength(raw) <= 4 * 1024 * 1024 ? { raw } : { reason: "invalid response" };
  } catch (e) {
    const code = (e as NodeJS.ErrnoException)?.code;
    if (code && Object.hasOwn(reasons, code)) return { reason: reasons[code as AcliCode], sandboxed: true };
    if (code === "ETIMEDOUT") return { reason: `timed out after ${seconds} seconds` };
    if (code === "ENOENT") return { reason: "missing acli" };
    if (code === "ENOBUFS" || code === "ERR_ENCODING_INVALID_ENCODED_DATA")
      return { reason: "invalid response" };
    return { reason: "command failed" };
  }
}
function siteFrom(text: string) {
  if (text.length > 6000) return "";
  const sites = Array.from(text.matchAll(/^[ \t]*Site:[ \t]*([^\r\n]*)/gim));
  if (/\P{ASCII}/u.test(sites[0]?.[1] ?? "")) return "";
  const site = sites[0]?.[1]
    ?.trim()
    .toLowerCase()
    .replace(/^https:\/\//, "")
    .replace(/\/$/, "");
  return sites.length === 1 && site ? verifiedSite(site) : "";
}
function verifiedSite(site: string) {
  if (site.length > 253 || !site.includes(".")) return "";
  if (site.split(".").every((label) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(label)))
    return `https://${site}`;
  return "";
}
function grantStatus(site: string, jira: Jira) {
  const project = jira.project_key.toUpperCase();
  if (!/^[A-Z][A-Z0-9_]{0,79}$/.test(project)) return "Set jira.project_key to check personal Jira grants.";
  const { problem, hashes } = grants();
  if (problem) return `${problem} for project ${project}.`;
  const labels = ["section", "attachments"];
  if (jira.acceptance_criteria_field.length <= 80 && field.test(jira.acceptance_criteria_field))
    labels.unshift(jira.acceptance_criteria_field);
  const status = labels.map(
    (label) => `${label} ${hasGrant(hashes, site, project, label) ? "matched" : "unmatched"}`,
  );
  return `jira.allow for ${project}. ${status.join(", ")}.`;
}
export function authStatus(live: boolean, jira: Jira, run?: Runner) {
  const missing = "WARN  Jira unavailable. Missing acli.";
  if (!live) return run || installed("acli") ? "OK  acli present, authentication unchecked" : missing;
  const { raw, reason, sandboxed: failed } = call(["auth", "status"], jira.auth_timeout_seconds, run);
  if (failed) return `WARN  Jira status (acli auth status) ${reason}`;
  if (reason) return reason === "missing acli" ? missing : `WARN  Jira status ${reason}`;
  const status = "OK  acli status succeeded. Issue access unchecked.",
    site = siteFrom(raw ?? "");
  if (!site)
    return "WARN  acli status succeeded but did not identify a single valid Jira site. Issue access unchecked. Run ticket <KEY> to check access.";
  const details = [`Reported Jira site ${site}.`];
  if (jira.trusted_criteria.length)
    details.push(
      `Workspace criteria site for ${jira.project_key} ${site === jira.trusted_criteria_site ? "matched" : "did not match"}.`,
    );
  details.push(grantStatus(site, jira));
  return `${status}\n${fence(details.join("\n"))}`;
}
