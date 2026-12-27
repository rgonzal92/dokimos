import type { CodeSymbol } from "../../store/codemap/types.ts";

// Wire fields from scip-code/scip, scip.proto.
// Only document paths and occurrences participate in C# links.
type Value = number | Uint8Array;
const decoder = new TextDecoder("utf8", { fatal: true });

function invalid(): never {
  throw new Error("Cannot read index.scip. Regenerate the SCIP index and retry map sync.");
}

function reader(bytes: Uint8Array) {
  let pos = 0;
  function uint() {
    let value = 0;
    for (let shift = 0; shift < 32; shift += 7) {
      const byte = bytes[pos++];
      if (byte === undefined) invalid();
      value += (byte & 127) * 2 ** shift;
      if (byte < 128 && value <= 0xffffffff) return value;
    }
    return invalid();
  }
  function take(size: number) {
    const start = pos;
    pos += size;
    if (pos > bytes.length) invalid();
    return bytes.subarray(start, pos);
  }
  return { uint, take, more: () => pos < bytes.length };
}

function* fields(bytes: Uint8Array): Generator<[number, Value]> {
  const data = reader(bytes);
  while (data.more()) {
    const key = data.uint();
    const tag = key >>> 3;
    if (!tag) invalid();
    switch (key & 7) {
      case 0:
        yield [tag, data.uint()];
        break;
      case 1:
        data.take(8);
        break;
      case 2:
        yield [tag, data.take(data.uint())];
        break;
      case 5:
        data.take(4);
        break;
      default:
        invalid();
    }
  }
}

function message(value: Value) {
  if (typeof value === "number") invalid();
  return value;
}

function text(value: Value) {
  try {
    return decoder.decode(message(value));
  } catch {
    return invalid();
  }
}

function typedLine(value: Value) {
  let line = 0;
  for (const [tag, n] of fields(message(value))) {
    if (tag === 1) line = typeof n === "number" ? n : invalid();
  }
  return line;
}

function appendRange(range: number[], value: Value) {
  if (typeof value === "number") range.push(value);
  else {
    const packed = reader(value);
    while (packed.more() && range.length <= 4) range.push(packed.uint());
  }
  if (range.length > 4) invalid();
}

function occurrence(bytes: Uint8Array) {
  let key = "",
    typed: number | undefined,
    roles = 0;
  const range: number[] = [];
  for (const [tag, value] of fields(bytes)) {
    if (tag === 1) appendRange(range, value);
    if (tag === 2) key = text(value);
    if (tag === 3) roles = typeof value === "number" ? value : invalid();
    if (tag === 8 || tag === 9) typed = typedLine(value);
  }
  if (typed === undefined && range.length !== 3 && range.length !== 4) invalid();
  return { key, line: (typed ?? range[0] ?? 0) + 1, definition: !!(roles & 1) };
}

function* documents(index: Uint8Array) {
  for (const [tag, value] of fields(index)) {
    if (tag !== 2) continue;
    const document = message(value);
    let path = "";
    for (const [tag, data] of fields(document)) {
      if (tag === 1) path = text(data);
    }
    if (!path) invalid();
    yield { path, document };
  }
}

type Service = { path: string; symbol: CodeSymbol };
type Uses = Map<CodeSymbol, Set<string>>;
type Targets = Map<string, Map<string, Service | null>>;

function typeName(key: string) {
  return /(?:^|[ /#])(\w+)#$/.exec(key)?.[1];
}

function identify(targets: Targets, key: string, service: Service) {
  const { symbol } = service;
  const found = targets.get(key) ?? new Map<string, Service | null>();
  const prior = found.get(symbol.kind);
  found.set(symbol.kind, prior === undefined || prior?.symbol === symbol ? service : null);
  targets.set(key, found);
}

function owners(symbols: CodeSymbol[]) {
  const spans = symbols.filter((s) =>
    ["api", "resolver", "worker", "consumer", "handler", "validator"].includes(s.kind),
  );
  const groups = Map.groupBy(spans, (s) =>
    JSON.stringify([s.line, s.end_line, s.kind, s.kind === "api" ? s.aliases[0] : s.name]),
  );
  const events = new Map<number, CodeSymbol[][]>();
  for (const group of groups.values()) {
    const first = group[0];
    if (!first) continue;
    for (const line of [first.line, first.end_line + 1]) {
      const list = events.get(line) ?? [];
      list.push(group);
      events.set(line, list);
    }
  }
  const active = new Set<CodeSymbol[]>();
  const lines = [...events.keys()].sort((a, b) => a - b);
  const rows = lines.map((line) => {
    for (const group of events.get(line) ?? []) {
      if (!active.delete(group)) active.add(group);
    }
    return active.size === 1 ? active.values().next().value : undefined;
  });
  return (line: number) => {
    let lo = 0,
      hi = lines.length;
    while (lo < hi) {
      const middle = (lo + hi) >>> 1;
      if ((lines[middle] ?? 0) <= line) lo = middle + 1;
      else hi = middle;
    }
    return rows[lo - 1] ?? [];
  };
}

function collect(document: Uint8Array, path: string, symbols: CodeSymbol[], uses: Uses, targets: Targets) {
  const at = owners(symbols);
  for (const [tag, value] of fields(document)) {
    if (tag !== 2) continue;
    const { key, line, definition } = occurrence(message(value));
    if (!key || key.startsWith("local ")) continue;
    const name = typeName(key) ?? /(?:^|[ /#])(\w+)#[^#/]+\)\.$/.exec(key)?.[1];
    if (!name) continue;
    for (const symbol of at(line)) {
      const service = symbol.kind === "handler" || symbol.kind === "validator";
      if (
        service &&
        ((definition && name === symbol.name) ||
          (!definition && key.endsWith("#") && symbol.aliases.includes(name)))
      ) {
        identify(targets, key, { path, symbol });
      }
      if (!definition && symbol.kind !== "validator") {
        const keys = uses.get(symbol) ?? new Set<string>();
        keys.add(key);
        uses.set(symbol, keys);
      }
    }
  }
}

function link(uses: Uses, targets: Targets) {
  const known = new Set<string>();
  for (const [key, bindings] of targets) {
    const name = typeName(key);
    if (name) for (const kind of bindings.keys()) known.add(`${kind}:${name}`);
  }
  for (const [source, keys] of uses) {
    const names = new Set([...keys].map(typeName));
    const exact = new Map<string, string>();
    const replaced = new Set<string>();
    for (const key of keys) {
      for (const match of targets.get(key)?.values() ?? []) {
        if (!match || match.symbol === source) continue;
        const { path, symbol } = match;
        const target = `${path}#${symbol.name}`;
        exact.set(target, symbol.kind);
        for (const name of [symbol.name, ...symbol.aliases]) replaced.add(`${symbol.kind}:${name}`);
      }
    }
    source.refs = source.refs.filter(([kind, name]) => {
      const binding = `${kind}:${name}`;
      return !replaced.has(binding) && !(names.has(name) && known.has(binding));
    });
    for (const [name, kind] of exact) source.refs.push([kind, name]);
  }
}

export function enrichScip(index: Uint8Array, files: ReadonlyMap<string, CodeSymbol[]>): void {
  if (!index.length) invalid();
  const uses: Uses = new Map();
  const targets: Targets = new Map();
  for (const { path, document } of documents(index)) {
    collect(document, path, files.get(path) ?? [], uses, targets);
  }
  link(uses, targets);
}
