import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { PNG } from "pngjs";
import { parse } from "valibot";
import { outcome } from "../src/core/models.ts";
import type { prepareBatch } from "../src/store/report.ts";

export function observeItems(
  live: ReturnType<typeof prepareBatch>,
  root: string,
  run: string,
  route = "/items",
) {
  const dir = join(".dokimos/runs", run);
  mkdirSync(join(root, dir), { recursive: true, mode: 0o700 });
  const screenshot_path = join(dir, "proof.png");
  writeFileSync(join(root, screenshot_path), PNG.sync.write(new PNG({ width: 1, height: 1 })), {
    mode: 0o600,
  });
  const { result } = parse(outcome, {
    result: {
      ok: true,
      steps_completed: 1,
      current_url: "",
      matched_route: route,
      screenshot_path,
      evidence: {
        console: 0,
        page: 0,
        http: 0,
        graphql_checked: 0,
        graphql_errors: 0,
        graphql_incomplete: 0,
      },
    },
  });
  if (!result) throw new Error("Missing result");
  live.observe(result);
}
