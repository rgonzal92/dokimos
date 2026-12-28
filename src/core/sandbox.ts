import { execFileSync } from "node:child_process";
import { trustedSystemFile } from "./_system.ts";

function systemLibraries(parser: string, timeoutMs: number) {
  const deps = execFileSync(trustedSystemFile("/usr/bin/ldd"), [parser], {
    cwd: "/",
    env: { PATH: "/usr/bin", LC_ALL: "C" },
    encoding: "utf8",
    stdio: ["ignore", "pipe", "ignore"],
    timeout: timeoutMs,
    maxBuffer: 256 * 1024,
  });
  return deps.match(/(?<!\S)\/\S+/g) ?? [];
}

type Sandbox = { infoFd: number; policyFd: number; timeoutMs: number };
export function bubblewrap(options: { network?: boolean } = {}) {
  return [
    trustedSystemFile("/usr/bin/bwrap"),
    "--unshare-all",
    "--unshare-user",
    ...(options.network ? ["--share-net", "--new-session"] : []),
    "--disable-userns",
    "--die-with-parent",
    "--clearenv",
    "--chdir",
    "/",
  ] as const;
}

export function bwrapCommand(tool: "pdfinfo" | "pdftotext", options: Sandbox, inspect = systemLibraries) {
  const { infoFd, policyFd, timeoutMs } = options;
  if (infoFd === policyFd || [infoFd, policyFd].some((fd) => fd < 3 || !Number.isSafeInteger(fd)))
    throw new Error("Expected separate sandbox descriptors.");
  if (!Number.isFinite(timeoutMs) || timeoutMs < 1) throw new Error("Sandbox deadline expired.");
  if (tool !== "pdfinfo" && tool !== "pdftotext") throw new Error("Unsupported parser.");
  const parser = trustedSystemFile(`/usr/bin/${tool}`);
  const paths = new Set([parser, ...inspect(parser, Math.floor(timeoutMs))]);
  const mounts = Array.from(paths)
    .sort()
    .flatMap((path) => ["--ro-bind", trustedSystemFile(path), path]);
  const limits = ["--as=268435456", "--cpu=3", "--core=0", "--fsize=0"];
  return [
    trustedSystemFile("/usr/bin/prlimit"),
    ...limits,
    "--",
    ...bubblewrap(),
    "--info-fd",
    String(infoFd),
    "--seccomp",
    String(policyFd),
    ...mounts,
    "--remount-ro",
    "/",
    "--",
    parser,
  ];
}
