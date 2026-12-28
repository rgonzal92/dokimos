import { once } from "node:events";
import { chmodSync, closeSync, constants, readFileSync, unlinkSync } from "node:fs";
import { createServer, type Socket } from "node:net";
import koffi from "koffi";
import type { BrowserContext } from "playwright-core";
import { peerCredentials, pidfdOpen } from "../../core/linux.ts";
import { BLOCKED, type Config, exists, HostError, same } from "./_profile.ts";
import type { Registry } from "./_registry.ts";

const wsl = "Shared Browser not available on WSL. Use default mode.";
const display = "Shared Browser requires a display and headless=false. Check /dokimos:setup.";
const unavailable = "Cannot verify native Linux. Use default mode.";
export function requireNative(cfg: Config) {
  if (!cfg.browser.shared || cfg.browser.headless) throw new HostError(display);
  requireDisplay();
}
export function requireDisplay() {
  if (["WSL_INTEROP", "WSL_DISTRO_NAME", "WSLENV"].some((k) => k in process.env)) throw new HostError(wsl);
  if (process.platform !== "linux") throw new HostError(unavailable);
  try {
    const boot = readFileSync("/proc/cmdline", "utf8");
    const release =
      readFileSync("/proc/sys/kernel/osrelease", "utf8") + readFileSync("/proc/version", "utf8");
    if (
      /microsoft|wsl/i.test(boot + release) ||
      ["/run/WSL", "/proc/sys/fs/binfmt_misc/WSLInterop", "/mnt/wslg"].some(exists)
    )
      throw new HostError(wsl);
    const roots = boot.split(/\s+/).filter((part) => part.startsWith("root="));
    if (roots.length !== 1 || !/^root=(?:\/dev\/|UUID=|PARTUUID=|LABEL=).+/.test(roots[0] ?? ""))
      throw new HostError(unavailable);
    closeSync(pidfdOpen(process.pid));
  } catch (e) {
    if (e instanceof HostError) throw e;
    throw new HostError(unavailable);
  }
  if (!process.env.DISPLAY && !process.env.WAYLAND_DISPLAY) throw new HostError(display);
}

const libc = koffi.load("libc.so.6");
const poll = libc.func("int poll(void *fds, unsigned long count, int timeout)");
export function proc(pid: number) {
  if (!Number.isSafeInteger(pid) || pid <= 0) throw new HostError(BLOCKED);
  const stat = readFileSync(`/proc/${pid}/stat`, "utf8");
  const fields = stat.slice(stat.lastIndexOf(") ") + 2).split(" ");
  const parent = Number(fields[1]),
    group = Number(fields[2]),
    start = Number(fields[19]);
  if (fields[0] === "Z" || ![parent, group, start].every(Number.isSafeInteger)) throw new HostError(BLOCKED);
  return { pid, parent, group, start };
}
export function peer(socket: Socket) {
  // Node's public net.Socket currently has no SO_PEERCRED accessor.
  const fd = (socket as Socket & { _handle?: { fd: number } })._handle?.fd;
  if (fd === undefined || fd < 0) throw new HostError(BLOCKED);
  const { pid, uid } = peerCredentials(fd);
  if (uid !== process.getuid?.()) throw new HostError(BLOCKED);
  return pid;
}
function check(pid: number, path: string, first: ReturnType<typeof proc>, reported: string[]) {
  let parent = first.parent;
  while (parent !== process.pid) {
    if (parent <= 1) throw new HostError(BLOCKED);
    parent = proc(parent).parent;
  }
  const procArgs = readFileSync(`/proc/${pid}/cmdline`, "utf8").split("\0").filter(Boolean);
  // Some Chromium builds replace argv with one process title. Verify the exact
  // argument vector on Playwright's private pipe and corroborate it with procfs.
  const args = procArgs.length === 1 ? reported : procArgs;
  const title = ` ${procArgs.join(" ")} `;
  if (
    !title.includes(` --user-data-dir=${path} `) ||
    !title.includes(" --remote-debugging-pipe ") ||
    / --(?:no-sandbox|type=|headless|remote-debugging-port)/.test(title)
  )
    throw new HostError(BLOCKED);
  const dirs = args.filter((arg) => arg.startsWith("--user-data-dir="));
  if (
    dirs.length !== 1 ||
    dirs[0] !== `--user-data-dir=${path}` ||
    !args.includes("--remote-debugging-pipe") ||
    args.some((s) => /^--(?:no-sandbox|type=|headless|remote-debugging-port)/.test(s)) ||
    JSON.stringify(first) !== JSON.stringify(proc(pid))
  )
    throw new HostError(BLOCKED);
}
export async function pin(context: BrowserContext, path: string) {
  const browser = context.browser();
  if (!browser) throw new HostError(BLOCKED);
  const cdp = await browser.newBrowserCDPSession();
  const entries = (await cdp.send("SystemInfo.getProcessInfo")).processInfo.filter(
    (item) => item.type === "browser",
  );
  const pid = entries[0]?.id;
  if (!pid || entries.length !== 1) throw new HostError(BLOCKED);
  const chrome = proc(pid),
    fd = pidfdOpen(pid);
  try {
    check(pid, path, chrome, (await cdp.send("Browser.getBrowserCommandLine")).arguments);
    return { chrome, exited: () => poll(new Int32Array([fd, 1]), 1, 0) === 1, close: () => closeSync(fd) };
  } catch (error) {
    closeSync(fd);
    throw error;
  }
}
export async function listen(reg: Registry, handle: (socket: Socket) => void) {
  const create = libc.func("int socket(int domain, int type, int protocol)");
  const bind = libc.func("int bind(int sockfd, void *addr, unsigned int len)");
  const address = reg.address();
  const fd = create(1, 1 | constants.O_NONBLOCK | 0o2000000, 0);
  try {
    const data = Buffer.alloc(110);
    data.writeUInt16LE(1);
    if (fd < 0 || Buffer.byteLength(address.path) > 107) throw new HostError(BLOCKED);
    data.write(address.path, 2);
    if (bind(fd, data, data.length) !== 0) throw new HostError(BLOCKED);
    chmodSync(reg.socket, 0o700);
  } catch (e) {
    if (fd >= 0) closeSync(fd);
    throw e;
  } finally {
    address.close();
  }
  const original = reg.socketInfo();
  const server = createServer(handle);
  server.listen({ fd });
  await once(server, "listening");
  return () => {
    server.close();
    if (!same(original, reg.socketInfo())) throw new HostError(BLOCKED);
    unlinkSync(reg.socket);
  };
}
