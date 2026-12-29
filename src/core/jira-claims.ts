export function jiraCitation(site: string, key: string, labels: string[], revision?: string) {
  return `jira ${site} ${key} ${labels.join("+")}${revision ? ` ${revision}` : ""}`;
}
export function uniqueClaim<T extends { expected: string }>(ticket: { claims: T[] }, expected: string) {
  const claims = ticket.claims.filter((c) => c.expected === expected);
  return claims.length === 1 ? claims[0] : undefined;
}
export const citation =
  /^jira https:\/\/[a-z0-9.-]+ [A-Z0-9_-]+ (?:section|customfield_\d+(?:\+section)?) [a-f0-9]{16}$/;
