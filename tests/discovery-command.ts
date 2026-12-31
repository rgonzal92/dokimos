import { spawnSync } from "node:child_process";
import { appendFileSync, readFileSync } from "node:fs";
import { dirname } from "node:path";
import { trustWorkspace } from "../src/core/files.ts";
import { readAsync } from "../src/store/read-process.ts";
import { main } from "../src/surface/commands.ts";

type Fixture = { trusted?: boolean; issue?: unknown; replies?: unknown[] };
export function discoveryCommand(cwd: string, args: string[], fixture: Fixture) {
  return spawnSync(process.execPath, [import.meta.filename, ...args], {
    cwd,
    encoding: "utf8",
    env: { HOME: fixture.trusted ? dirname(cwd) : cwd, PATH: process.env.PATH },
    input: JSON.stringify(fixture),
  });
}

if (import.meta.main) {
  const { issue, replies, trusted }: Fixture = JSON.parse(readFileSync(0, "utf8"));
  if (trusted) trustWorkspace(process.cwd());
  const response = () => ({
    pid: 1,
    output: [],
    stderr: "",
    status: 0,
    signal: null,
    stdout: JSON.stringify(replies?.shift()),
  });
  await main(process.argv.slice(2), {
    jira: () => {
      appendFileSync("calls", "acli ");
      return JSON.stringify(issue);
    },
    run: (command, args, options) => {
      appendFileSync("calls", "worker ");
      return replies ? response() : spawnSync(command, args, options);
    },
    read: async (input, timeout, signal) => {
      appendFileSync("calls", "worker ");
      return replies ? response() : readAsync(input, timeout, signal);
    },
  });
}
