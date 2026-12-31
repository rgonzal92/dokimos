export function jiraCitation(site: string, key: string, labels: string[], revision?: string) {
  return `jira ${site} ${key} ${labels.join("+")}${revision ? ` ${revision}` : ""}`;
}
export function uniqueClaim<T extends { expected: string }>(ticket: { claims: T[] }, expected: string) {
  const claims = ticket.claims.filter((c) => c.expected === expected);
  return claims.length === 1 ? claims[0] : undefined;
}
export const citation =
  /^jira https:\/\/[a-z0-9.-]+(?::\d+)?(?:\/[A-Za-z0-9._~-]+)* [A-Z0-9_-]+ (?:(?:section|customfield_\d+(?:\+section)?)(?:\+description)?|description) [a-f0-9]{16}$/;

export function verifiedSite(site: string) {
  if (site.length > 512 || !/^https:\/\/[a-z0-9.-]+(?::[0-9]+)?(?:\/[a-z0-9._~-]+)*$/i.test(site)) return "";
  try {
    const url = new URL(site);
    if (
      url.hostname.length > 253 ||
      !url.hostname.includes(".") ||
      site.split("/").some((part) => part === "." || part === "..")
    )
      return "";
    if (!url.hostname.split(".").every((part) => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(part)))
      return "";
    return url.origin + (url.pathname === "/" ? "" : url.pathname);
  } catch {
    return "";
  }
}
