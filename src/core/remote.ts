import { spawnSync } from "node:child_process";
import { accessSync, constants, existsSync, realpathSync, statSync } from "node:fs";
import { homedir } from "node:os";
import { isAbsolute, join } from "node:path";
import { bubblewrap } from "./sandbox.ts";

type Tool = "acli" | "glab";
export type Runner = (args: string[], timeoutMs: number) => string;
export function installed(tool: Tool) {
  for (const dir of (process.env.PATH ?? "").split(":")) {
    if (!isAbsolute(dir)) continue;
    try {
      const path = realpathSync(join(dir, tool));
      if (path.startsWith(`${process.cwd()}/`)) continue;
      const info = statSync(path);
      if (!info.isFile() || info.mode & 0o022 || ![0, process.getuid?.()].includes(info.uid)) continue;
      accessSync(path, constants.X_OK);
      return path;
    } catch {}
  }
}
const binds = [
  "/usr/lib",
  "/usr/lib64",
  "/lib",
  "/lib64",
  "/bin/sh",
  "/etc/ssl/certs",
  "/etc/resolv.conf",
  "/etc/nsswitch.conf",
  "/etc/hosts",
  "/etc/localtime",
];
const quiet = {
  NO_PROMPT: "1",
  GLAB_CHECK_UPDATE: "false",
  GLAB_SEND_TELEMETRY: "false",
  GLAB_ENABLE_CI_AUTOLOGIN: "false",
};
function mounts(tool: Tool, path: string) {
  const flags = binds
    .filter((name) => existsSync(name))
    .flatMap((name) => ["--ro-bind", realpathSync(name), name]);
  const names = tool === "glab" ? ["glab-cli"] : ["acli", "atlassian"];
  for (const name of names) {
    const dir = join(homedir(), ".config", name);
    if (!existsSync(dir)) continue;
    if (realpathSync(dir) !== dir || dir.startsWith(`${process.cwd()}/`) || !statSync(dir).isDirectory())
      throw new Error("Unsafe config path.");
    flags.push("--ro-bind", dir, `/home/client/.config/${name}`);
  }
  return [...flags, "--ro-bind", path, `/bin/${tool}`];
}

function command(tool: Tool, path: string, args: string[]) {
  const env = {
    HOME: "/home/client",
    PATH: "/bin",
    XDG_CONFIG_HOME: "/home/client/.config",
    ...(tool === "glab" ? quiet : {}),
  };
  const flags = Object.entries(env).flatMap(([key, value]) => ["--setenv", key, value]);
  return [
    "--proc",
    "/proc",
    "--dev",
    "/dev",
    "--dir",
    "/home/client/.config",
    ...mounts(tool, path),
    ...flags,
    "--remount-ro",
    "/",
    "--",
    `/bin/${tool}`,
    ...args,
  ];
}
export function sandboxed(tool: Tool): Runner {
  return (args, timeoutMs) => {
    const path = installed(tool);
    if (!path) throw Object.assign(new Error("Missing command."), { code: "ENOENT" });
    const [binary, ...isolation] = bubblewrap({ network: true });
    const proc = spawnSync(binary, [...isolation, ...command(tool, path, args)], {
      cwd: "/",
      env: {},
      stdio: ["ignore", "pipe", "ignore"],
      timeout: Math.max(1, Math.floor(timeoutMs)),
      killSignal: "SIGKILL",
      maxBuffer: 4 * 1024 * 1024,
    });
    if (proc.error) throw proc.error;
    if (proc.status !== 0) throw Object.assign(new Error("Command failed."), { code: "FAILED" });
    return new TextDecoder("utf8", { fatal: true }).decode(proc.stdout);
  };
}
