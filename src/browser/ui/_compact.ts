import type { Row } from "./_tree.ts";

const boundaries = new Set(["row", "listitem", "dialog", "alertdialog", "iframe"]);
function uncertain(row: Row) {
  return boundaries.has(row.role ?? "") || /…|\[masked\]/.test(row.text);
}
function control(row: Row) {
  return (
    !!row.token &&
    /^(button|link|textbox|searchbox|checkbox|radio|switch|spinbutton|combobox|alert|status)$/.test(
      row.token.role,
    )
  );
}
export function changes(previous: Row[], current: Row[]) {
  if (previous.some(uncertain) || current.some(uncertain)) return;
  const before = new Map(previous.map((row) => [row.token?.raw, row.text]));
  const now = new Set(current.map((row) => row.token?.raw));
  const changed = current.filter((row) => row.token && before.get(row.token.raw) !== row.text);
  const removed = previous.filter((row) => row.token && !now.has(row.token.raw));
  if (!changed.every(control) || !removed.every(control)) return;
  function context(
    rows: Row[],
    other: ReadonlySet<string | undefined> | ReadonlyMap<string | undefined, string>,
  ) {
    return rows
      .filter((row) => !row.hint && (!control(row) || other.has(row.token?.raw)))
      .map((row) => (control(row) ? row.token?.raw : row.text))
      .join("\n");
  }
  if (context(previous, now) !== context(current, before)) return;
  const gone = removed.map((row) => ({
    text: `Removed: ${row.text.trimStart().slice((row.token?.raw.length ?? 0) + 1)}`,
  }));
  return [...gone, ...changed];
}
