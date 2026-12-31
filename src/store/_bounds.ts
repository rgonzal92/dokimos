import { observedPrefix } from "../core/operations.ts";
export const reusableIntent = `intent NOT GLOB '${observedPrefix}*'`;
export const rowLimit = 10_000;

export function pageBounds(limit: number, offset = 0) {
  if (
    !Number.isInteger(limit) ||
    limit < 1 ||
    limit > 100 ||
    !Number.isInteger(offset) ||
    offset < 0 ||
    offset > rowLimit
  )
    throw new RangeError("Use a page size from 1 to 100 and an offset from 0 to 10,000.");
}

export function complete<T>(rows: T[]) {
  if (rows.length > rowLimit)
    throw new Error("The saved data exceeds the lookup limit. Results are incomplete.");
  return rows;
}

export const sourceOnly = new WeakSet<object>();
