import type { SpawnSyncOptionsWithStringEncoding, SpawnSyncReturns } from "node:child_process";
import { fileURLToPath } from "node:url";

export type Runner = (
  command: string,
  args: string[],
  options: SpawnSyncOptionsWithStringEncoding,
) => SpawnSyncReturns<string>;

export function runReader(run: Runner, reader: "_reader" | "map-report", input: string, timeout: number) {
  const path = fileURLToPath(new URL(`../../dist/map/${reader}.mjs`, import.meta.url));
  return run(process.execPath, [path], {
    input,
    timeout,
    killSignal: "SIGKILL",
    maxBuffer: 1048576,
    encoding: "utf8",
  });
}
