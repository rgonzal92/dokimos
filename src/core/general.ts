import { declaredPageRoute } from "./endpoints.ts";
import { shown } from "./sanitize.ts";

export const checkpoints: ReadonlyMap<string, string> = new Map([
  ["Render", "Ready Page shows usable content"],
  ["Interact", "Ordinary interaction leaves the Page responsive without a crash"],
  ["Persist", "After one authorized confirmed save, reopening shows the saved change"],
  ["Withhold", "User-facing screen shows no raw exception"],
]);

export function generalPage(page: string) {
  return shown(page) === page && !page.includes("#") && declaredPageRoute(page) === page;
}
