import type { CodeSymbol } from "../../store/codemap/types.ts";

export type Member = { path: string; symbol: CodeSymbol };
export type Type = {
  key: string;
  name: string;
  arity: number;
  usings: string[];
  aliases: Map<string, string>;
  bases: string[];
  parts: CodeSymbol[];
  methods: Map<string, Member[]>;
  members: Member[];
  test: boolean;
};
const testProject = /(?:^|[._-])(?:unit|integration|functional|acceptance|e2e)?(?:tests?|specs?|mocks?)$/i;

export function values(item: CodeSymbol, kind: string) {
  return item.refs.flatMap(([key, value]) => (key === kind ? [value] : []));
}
export function has(item: CodeSymbol, kind: string) {
  return item.refs.some(([key]) => key === kind);
}
function plain(name: string) {
  return name.replace(/Async$/, "");
}

function split(text: string) {
  const clean = text.replace(/\s+|\?$|^global::/g, "");
  const open = clean.indexOf("<");
  const args = open < 0 ? "" : clean.slice(open + 1, -1);
  let depth = 0,
    arity = args || open >= 0 ? 1 : 0;
  for (const letter of args) {
    if (letter === "<") depth++;
    else if (letter === ">") depth--;
    else if (letter === "," && !depth) arity++;
  }
  return { path: open < 0 ? clean : clean.slice(0, open), args, arity };
}
function shortOf(key: string) {
  const [name = "", arity = "0"] = (key.split(".").at(-1) ?? key).split("#");
  return { name, arity: Number(arity) };
}

type Context = Pick<Type, "key" | "usings" | "aliases">;
function contextOf(item: CodeSymbol, key = ""): Context {
  const aliases = new Map(
    values(item, "alias").map((text) => text.split("=") as [name: string, target: string]),
  );
  return { key, usings: values(item, "using"), aliases };
}

export class Types {
  readonly all = new Map<string, Type>();
  readonly #short = new Map<string, Type[]>();
  readonly #injections: { service: string; target: string; context: Context }[] = [];
  readonly #resolved = new Map<string, Type | null | undefined>();
  readonly #implementers = new Map<Type, { type: Type; args: string }[]>();
  readonly owners = new Map<CodeSymbol, Type>();

  constructor(files: ReadonlyMap<string, CodeSymbol[]>) {
    for (const [path, items] of files) this.#add(path, items);
    for (const type of this.all.values()) {
      const key = `${type.name}#${type.arity}`;
      const group = this.#short.get(key) ?? [];
      group.push(type);
      this.#short.set(key, group);
    }
    for (const type of this.all.values()) this.#connect(type);
  }

  #add(path: string, items: CodeSymbol[]) {
    const test = path
      .split("/")
      .slice(0, -1)
      .some((folder) => testProject.test(folder));
    let current: Type | undefined;
    for (const symbol of items) {
      if (symbol.kind === "injection" && !test)
        this.#injections.push({
          service: String(symbol.owner),
          target: symbol.name,
          context: contextOf(symbol),
        });
      if (symbol.kind === "csharp-type") current = this.#type(symbol, test);
      else if (current) {
        this.owners.set(symbol, current);
        current.members.push({ path, symbol });
        const name = plain(symbol.method);
        if (name) current.methods.set(name, [...(current.methods.get(name) ?? []), { path, symbol }]);
      }
    }
  }

  #type(symbol: CodeSymbol, test: boolean) {
    const context = contextOf(symbol, symbol.name);
    const type: Type = this.all.get(symbol.name) ?? {
      ...context,
      ...shortOf(symbol.name),
      bases: [],
      parts: [],
      methods: new Map(),
      members: [],
      test,
    };
    type.parts.push(symbol);
    type.bases.push(...values(symbol, "base"));
    if (type.parts.length > 1) type.usings.push(...context.usings);
    this.all.set(symbol.name, type);
    this.owners.set(symbol, type);
    return type;
  }

  resolve(text: string, from: Context): Type | null | undefined {
    const cached = `${from.key}\0${from.usings.join()}\0${text}`;
    if (!this.#resolved.has(cached)) this.#resolved.set(cached, this.#find(text, from));
    return this.#resolved.get(cached);
  }
  #find(text: string, from: Context) {
    const parsed = split(text);
    const [first = "", ...rest] = parsed.path.split(".");
    const path = [from.aliases.get(first) ?? first, ...rest].join(".");
    const suffix = parsed.arity ? `#${parsed.arity}` : "";
    const candidates = this.#short.get(`${path.split(".").at(-1)}#${parsed.arity}`) ?? [];
    if (!candidates.length) return;
    for (let scope = from.key; ; scope = scope.slice(0, Math.max(0, scope.lastIndexOf(".")))) {
      const found = this.all.get(`${scope ? `${scope}.` : ""}${path}${suffix}`);
      if (found) return found;
      if (!scope) break;
    }
    const imported = new Set(from.usings.flatMap((name) => this.all.get(`${name}.${path}${suffix}`) ?? []));
    if (imported.size === 1) return [...imported][0];
    if (imported.size) return null;
    const ending = candidates.filter((c) => `.${c.key}`.endsWith(`.${path}${suffix}`));
    return ending.length > 1 ? null : ending[0];
  }

  chain(type: Type) {
    const found = new Set([type]);
    for (const item of found)
      for (const base of item.bases) {
        const parent = this.resolve(base, item);
        if (parent && !this.#is(parent, "interface")) found.add(parent);
      }
    return [...found];
  }
  #is(type: Type, kind: string) {
    return type.parts.some((part) => has(part, kind));
  }
  #connect(type: Type) {
    if (type.test || this.#is(type, "interface") || this.#is(type, "abstract")) return;
    const queue = [type];
    const seen = new Set<Type>();
    for (const item of queue) {
      if (seen.has(item)) continue;
      seen.add(item);
      for (const base of item.bases) {
        const parent = this.resolve(base, item);
        if (!parent) continue;
        const list = this.#implementers.get(parent) ?? [];
        list.push({ type, args: split(base).args });
        this.#implementers.set(parent, list);
        queue.push(parent);
      }
    }
  }

  implementation(text: string, from: Type): Type | null | undefined {
    const wanted = this.resolve(text, from);
    if (!wanted) return wanted;
    if (!this.#is(wanted, "interface") && !this.#is(wanted, "abstract")) return wanted;
    const { args } = split(text);
    const all = this.#implementers.get(wanted) ?? [];
    const exact = all.filter((item) => item.args === args);
    const open = all.filter((item) => item.type.arity > 0);
    const found = new Set((exact.length ? exact : open.length ? open : all).map((item) => item.type));
    if (found.size < 2) return [...found][0];
    const registered = new Set<Type>();
    for (const { service, target, context } of this.#injections) {
      const type = this.resolve(service, context) === wanted ? this.resolve(target, context) : undefined;
      if (type && found.has(type)) registered.add(type);
    }
    return registered.size === 1 ? [...registered][0] : null;
  }

  method(type: Type, name: string) {
    for (const item of this.chain(type)) {
      const found = item.methods.get(plain(name))?.filter(({ symbol }) => !has(symbol, "abstract"));
      if (found?.length) return found;
    }
  }
}
