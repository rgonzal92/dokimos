import { type loadConfig, pageLabel } from "../core/config.ts";
import { ensure, type validateStart } from "../core/report/index.ts";

type Config = ReturnType<typeof loadConfig>;
type Wanted = NonNullable<ReturnType<typeof validateStart>["start_check"]>;

export function startFields({ start_check }: Config, wanted: Wanted = {}) {
  const builtin = (["account", "role"] as const).flatMap((name) => {
    const marker = start_check?.[name],
      label = name === "account" ? undefined : wanted[name];
    ensure(
      marker || !label,
      `Configure ${name} in [start_check] through /dokimos:setup before naming it in start.`,
    );
    ensure(!label || pageLabel(label), "Use plain visible text for start_check labels.");
    return marker ? [{ name, marker: [marker[0], label ?? marker[1]] as [string, string] }] : [];
  });
  const configured = start_check?.context_markers ?? {};
  const overrides = wanted.context_markers ?? {};
  for (const [name, label] of Object.entries(overrides)) {
    ensure(
      Object.hasOwn(configured, name),
      "Configure each context marker in [start_check.context_markers] through /dokimos:setup before naming it in start.",
    );
    ensure(pageLabel(label), "Name each context marker in start_check as plain visible text.");
  }
  return [
    ...builtin,
    ...Object.entries(configured).map(([name, marker]) => ({
      name,
      marker: [marker[0], overrides[name] ?? marker[1]] as [string, string],
    })),
  ];
}

export function historicalMarkers(key: string, value: unknown) {
  if (
    (key !== "live" && key !== "start_check") ||
    !value ||
    typeof value !== "object" ||
    !("agency" in value)
  )
    return value;
  const { agency, ...rest } = value;
  const field = key === "live" ? "context" : "context_markers";
  const markers = Reflect.get(rest, field) ?? {};
  ensure(!Object.hasOwn(markers, "scope"), "Conflicting historical context markers. Preserve the journal.");
  return { ...rest, [field]: { ...markers, scope: agency } };
}
