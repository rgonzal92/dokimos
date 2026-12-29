import { execFile, type SpawnSyncOptionsWithStringEncoding, type SpawnSyncReturns } from "node:child_process";
import { fileURLToPath } from "node:url";

export type Runner = (
  command: string,
  args: string[],
  options: SpawnSyncOptionsWithStringEncoding,
) => SpawnSyncReturns<string>;

export type Reply = Pick<SpawnSyncReturns<string>, "status" | "stdout" | "error">;

const limits = { killSignal: "SIGKILL", maxBuffer: 1048576, encoding: "utf8" } as const;
function bundle(reader: "_reader" | "map-report") {
  return fileURLToPath(new URL(`../../dist/map/${reader}.mjs`, import.meta.url));
}

export function runReader(run: Runner, reader: "_reader" | "map-report", input: string, timeout: number) {
  return run(process.execPath, [bundle(reader)], { ...limits, input, timeout });
}

export function readAsync(input: string, timeout: number, signal: AbortSignal, launch = execFile) {
  return new Promise<Reply>((resolve) => {
    signal.throwIfAborted();
    let result: Reply = { status: null, stdout: "" };
    let stopped = false;
    const child = launch(
      process.execPath,
      [bundle("map-report")],
      { ...limits, timeout },
      (error, stdout) => {
        if (!error) result = { status: 0, stdout };
        else if (!stopped && error.killed && error.signal === limits.killSignal)
          result.error = Object.assign(new Error(), { code: "ETIMEDOUT" });
      },
    );
    const stop = () => {
      stopped = true;
      child.kill(limits.killSignal);
    };
    signal.addEventListener("abort", stop, { once: true });
    child.once("close", () => {
      signal.removeEventListener("abort", stop);
      resolve(result);
    });
    child.stdin?.on("error", stop);
    child.stdin?.end(input);
  });
}
