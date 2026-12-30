import { type loadConfig, pageLabel } from "../core/config.ts";
import { ensure, type validateStart } from "../core/report/index.ts";

type Config = ReturnType<typeof loadConfig>;
type Wanted = NonNullable<ReturnType<typeof validateStart>["start_check"]>;

export function startFields({ start_check }: Config, wanted: Wanted = {}) {
  const builtin = (["account", "role", "agency"] as const).flatMap((name) => {
    const marker = start_check?.[name],
      label = name === "account" ? undefined : wanted[name];
    ensure(
      marker || !label,
      `Configure ${name} in [start_check] through /dokimos:setup before naming it in start.`,
    );
    ensure(!label || pageLabel(label), "Name the role or Agency in start_check as plain visible text.");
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
