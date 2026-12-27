import { constants, existsSync, fstatSync } from "node:fs";
import { machine } from "node:os";
import { getSystemErrorName } from "node:util";
import koffi from "koffi";
import { trustedSystemFile } from "./_system.ts";

const libc = koffi.load("libc.so.6");
const open = libc.func("int openat(int dirfd, const char *pathname, int flags, unsigned int mode)");
const closeOnExec = 0o2000000;

function checked(result: number) {
  if (result >= 0) return result;
  const errno = -koffi.errno();
  const code = getSystemErrorName(errno);
  throw Object.assign(new Error(code), { code, errno });
}

function checkName(name: string) {
  if (
    !name ||
    name === "." ||
    name === ".." ||
    name.includes("/") ||
    name.includes("\0") ||
    !name.isWellFormed()
  )
    throw new Error("Use a direct path.");
}

export function openAt(dir: number, name: string, flags: number, mode = 0o600) {
  checkName(name);
  const safe = constants.O_NOFOLLOW | constants.O_NONBLOCK | constants.O_NOCTTY | closeOnExec;
  return checked(open(dir, name, flags | safe, mode));
}

const lock = libc.func("int flock(int fd, int operation)");
const LOCK_SH = 1,
  LOCK_EX = 2,
  LOCK_NB = 4,
  LOCK_UN = 8;

export function flock(fd: number, options: { shared?: boolean; nonblocking?: boolean } = {}) {
  checked(lock(fd, (options.shared ? LOCK_SH : LOCK_EX) | (options.nonblocking ? LOCK_NB : 0)));
}
export function unlock(fd: number) {
  checked(lock(fd, LOCK_UN));
}

const mkdir = libc.func("int mkdirat(int dirfd, const char *pathname, unsigned int mode)");
export function createDirectoryAt(dir: number, name: string) {
  checkName(name);
  if (mkdir(dir, name, 0o700) < 0 && koffi.errno() !== koffi.os.errno.EEXIST) checked(-1);
}

export function pidfdOpen(pid: number) {
  if (!Number.isInteger(pid) || pid <= 0 || pid > 0x7fffffff) throw new Error("Invalid process ID.");
  const pidfd = libc.func("int pidfd_open(int pid, unsigned int flags)");
  return checked(pidfd(pid, 0));
}

export function peerCredentials(fd: number) {
  const socketOption = libc.func("int getsockopt(int fd,int level,int option,void *value,void *length)");
  const SOL_SOCKET = 1,
    SO_PEERCRED = 17;
  const data = new Uint32Array(3);
  const length = new Uint32Array([data.byteLength]);
  checked(socketOption(fd, SOL_SOCKET, SO_PEERCRED, data, length));
  const [pid, uid, gid] = data;
  if (
    length[0] !== data.byteLength ||
    !pid ||
    pid > 0x7fffffff ||
    uid === undefined ||
    gid === undefined ||
    uid === 0xffffffff ||
    gid === 0xffffffff
  )
    throw new Error("Invalid local socket peer.");
  return { pid, uid, gid };
}

export function memfdCreate(name: string) {
  checkName(name);
  const memfd = libc.func("int memfd_create(const char *name,unsigned int flags)");
  const MFD_CLOEXEC = 1;
  return checked(memfd(name, MFD_CLOEXEC));
}

function seccompLibrary() {
  const path = ["/usr/lib", "/usr/lib64", `/usr/lib/${machine()}-linux-gnu`]
    .map((dir) => `${dir}/libseccomp.so.2`)
    .find((file) => existsSync(file));
  if (!path) throw new Error("Missing libseccomp.");
  return koffi.load(trustedSystemFile(path));
}

export function writeProcessFilter(fd: number) {
  if (fstatSync(fd).size) throw new Error("Expected an empty policy file.");
  const seccomp = seccompLibrary();
  const init = seccomp.func("void *seccomp_init(uint32_t action)");
  const release = seccomp.func("void seccomp_release(void *ctx)");
  const syscall = seccomp.func("int seccomp_syscall_resolve_name(const char *name)");
  const add = seccomp.func("int seccomp_rule_add(void *ctx,uint32_t action,int syscall,unsigned int count)");
  const save = seccomp.func("int seccomp_export_bpf(void *ctx,int fd)");
  const seek = libc.func("long lseek(int fd,long offset,int whence)");
  const SCMP_ACT_ALLOW = 0x7fff0000,
    SCMP_ACT_KILL = 0;
  const ctx = init(SCMP_ACT_ALLOW);
  if (!ctx) throw new Error("Cannot create process filter.");
  try {
    for (const name of ["fork", "vfork", "clone", "clone3"]) {
      const number = syscall(name);
      if (number < 0 && !name.startsWith("clone")) continue;
      if (number < 0 || add(ctx, SCMP_ACT_KILL, number, 0)) throw new Error("Cannot block process creation.");
    }
    if (save(ctx, fd) || !fstatSync(fd).size || seek(fd, 0, 0) !== 0)
      throw new Error("Cannot write process filter.");
  } finally {
    release(ctx);
  }
}
