import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  chmodSync,
  closeSync,
  constants,
  fstatSync,
  linkSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import {
  openDirectory,
  personalStorage,
  readAllowlist,
  readRegular,
  requireApproval,
} from "../src/core/files.ts";
import {
  flock,
  memfdCreate,
  openAt,
  peerCredentials,
  pidfdOpen,
  writeProcessFilter,
} from "../src/core/linux.ts";
import { bwrapCommand } from "../src/core/sandbox.ts";

let home: string;
beforeEach(() => {
  home = mkdtempSync(join(tmpdir(), "dokimos-files-"));
});
afterEach(() => {
  rmSync(home, { recursive: true });
});

test("read a bounded regular file without following any link", () => {
  const folder = join(home, "source");
  mkdirSync(folder);
  const file = join(folder, "example");
  writeFileSync(file, "hello", { mode: 0o600 });
  const read = (path = file, limit = 5) => readRegular(path, { limit }).toString();
  expect(read()).toEqual("hello");
  expect(() => read(file, 4)).toThrow(/Unsafe/);
  expect(() => read(folder)).toThrow(/regular/);
  expect(() => read(`${folder}/../source/example`)).toThrow(/direct path/);
  expect(() => read(`${file}\0suffix`)).toThrow(/direct path/);
  symlinkSync(file, join(home, "link"));
  symlinkSync(folder, join(home, "parent"));
  expect(() => read(join(home, "link"))).toThrow(/ELOOP/);
  expect(() => read(join(home, "parent", "example"))).toThrow(/ENOTDIR|ELOOP/);
  chmodSync(file, 0o644);
  expect(() => read()).toThrow(/Unsafe/);
  expect(readRegular(file, { limit: 5, private: false }).toString()).toBe("hello");
  linkSync(file, join(home, "hard"));
  expect(() => readRegular(file, { limit: 5, private: false })).toThrow(/Unsafe/);
});

test("a held workspace lock rejects competing writers immediately", () => {
  let held: number | null = openDirectory(home);
  const contender = openDirectory(home);
  try {
    flock(held, { shared: true });
    expect(() => flock(contender, { nonblocking: true })).toThrow(/EAGAIN/);
    closeSync(held);
    held = null;
    flock(contender, { nonblocking: true });
    const fd = openAt(contender, "state", constants.O_CREAT | constants.O_EXCL | constants.O_WRONLY);
    closeSync(fd);
    expect(statSync(join(home, "state")).mode & 0o777).toBe(0o600);
  } finally {
    if (held !== null) closeSync(held);
    closeSync(contender);
  }
});

test("grant one control in one workspace from private storage only", () => {
  vi.stubEnv("HOME", home);
  try {
    const root = join(home, ".local/share/dokimos");
    const identity = ["/items", "3 Pending"];
    const digest = createHash("sha256")
      .update(JSON.stringify([process.cwd(), identity]))
      .digest("hex");
    expect(() => requireApproval(identity, "button")).toThrow(digest);
    expect(personalStorage()).toBe(root);
    expect(statSync(root).mode & 0o7777).toBe(0o700);
    const grant = join(root, "counted.allow");
    writeFileSync(grant, `${digest}\r\n`, { mode: 0o600 });
    requireApproval(identity, "button");
    expect(() => requireApproval(["else"], "button")).toThrow(/Personal approval required/);
    chmodSync(grant, 0o640);
    expect(() => requireApproval(identity, "button")).toThrow(/0600/);
    chmodSync(grant, 0o600);
    writeFileSync(grant, `${digest}\nbroken`);
    expect(() => readAllowlist("counted.allow")).toThrow(/SHA-256/);
    expect(() => readAllowlist("../counted.allow")).toThrow(/direct path/);
    chmodSync(root, 0o755);
    expect(() => personalStorage()).toThrow(/Unsafe/);
  } finally {
    vi.unstubAllEnvs();
  }
});

test("pin a live process and identify a local socket peer", () => {
  const pidfd = pidfdOpen(process.pid);
  try {
    expect(readFileSync(`/proc/self/fdinfo/${pidfd}`, "utf8")).toContain(`Pid:\t${process.pid}\n`);
    expect(() => peerCredentials(pidfd)).toThrow(/ENOTSOCK/);
  } finally {
    closeSync(pidfd);
  }
  const child = spawnSync(
    process.execPath,
    [
      "--input-type=module",
      "-e",
      "import {peerCredentials} from './src/core/linux.ts';console.log(JSON.stringify(peerCredentials(3)))",
    ],
    { stdio: ["ignore", "pipe", "pipe", "pipe"], encoding: "utf8", timeout: 3000 },
  );
  expect(child.status, child.stderr).toBe(0);
  expect(JSON.parse(child.stdout)).toEqual({
    pid: process.pid,
    uid: process.getuid?.(),
    gid: process.getgid?.(),
  });
});

test("a seccomp program is ready for bubblewrap on a fresh anonymous descriptor", () => {
  const fd = memfdCreate("policy");
  try {
    writeProcessFilter(fd);
    const bytes = readFileSync(fd);
    expect(bytes.length).toBeGreaterThan(0);
    expect(bytes.length % 8).toBe(0);
    expect(bytes.length).toBe(fstatSync(fd).size);
    expect(() => writeProcessFilter(fd)).toThrow(/empty/);
  } finally {
    closeSync(fd);
  }
});

test("the helper command isolates namespaces, limits resources and mounts only the parser and its libraries", () => {
  const args = bwrapCommand("pdfinfo", { infoFd: 3, policyFd: 4, timeoutMs: 2000 });
  expect(args).toEqual(
    expect.arrayContaining([
      "--as=268435456",
      "--cpu=3",
      "--fsize=0",
      "--core=0",
      "--disable-userns",
      "--unshare-all",
      "--unshare-user",
      "--clearenv",
      "--die-with-parent",
    ]),
  );
  expect(args.join(" ")).toContain("--info-fd 3 --seccomp 4");
  expect(args.slice(-4)).toEqual(["--remount-ro", "/", "--", "/usr/bin/pdfinfo"]);
  expect(args.flatMap((arg, i) => (arg === "--ro-bind" ? [args[i + 2]] : []))).toEqual(
    expect.arrayContaining(["/usr/bin/pdfinfo", expect.stringContaining("libc.so")]),
  );
  expect(() => bwrapCommand("pdfinfo", { infoFd: 3, policyFd: 3, timeoutMs: 500 })).toThrow(/descriptor/);
});
