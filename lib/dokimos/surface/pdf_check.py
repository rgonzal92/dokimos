"""One user-selected PDF. Pass bytes to isolated local tools only after verifying isolation."""

import ctypes
import json
import os
import re
import select
import signal
import stat
import subprocess
import sys
import termios
from collections.abc import Callable
from contextlib import ExitStack, suppress
from pathlib import Path
from time import monotonic
from types import FrameType
from typing import Literal

from dokimos.core.files import regular_file

type Worker = Callable[[bytes, int | None, int, float], bytes]
type CommandBuilder = Callable[[Literal["pdfinfo", "pdftotext"], int, int, float], list[str]]

INPUT_LIMIT = 5 * 1024**2
OUTPUT_LIMIT = 256 * 1024
FAILURES = (
    OSError,
    ValueError,
    KeyError,
    TypeError,
    termios.error,
    subprocess.SubprocessError,
    AttributeError,
)


def _trusted(name: str) -> str:
    path = Path(name).resolve(strict=True)
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid or info.st_mode & 0o022:
        raise ValueError
    return str(path)


def _filter(fd: int) -> None:
    # Deny process creation in the parser alone. A UID-wide process cap would count other apps.
    arch = os.uname().machine
    paths = [
        Path("/usr/lib/libseccomp.so.2"),
        Path("/usr/lib64/libseccomp.so.2"),
        Path(f"/usr/lib/{arch}-linux-gnu/libseccomp.so.2"),
    ]
    library = next((path for path in paths if path.exists()), None)
    if not library:
        raise ValueError
    lib = ctypes.CDLL(_trusted(str(library)))
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_release.restype = None
    ctx = ctypes.c_void_p(lib.seccomp_init(0x7FFF0000))  # SCMP_ACT_ALLOW
    if not ctx:
        raise ValueError
    try:
        for name, required in ((b"fork", False), (b"vfork", False), (b"clone", True), (b"clone3", True)):
            number = lib.seccomp_syscall_resolve_name(name)
            if number < 0:
                if required:
                    raise ValueError
                continue
            if lib.seccomp_rule_add(ctx, 0, number, 0):  # SCMP_ACT_KILL
                raise ValueError
        if lib.seccomp_export_bpf(ctx, fd) or not os.lseek(fd, 0, os.SEEK_END):
            raise ValueError
        os.lseek(fd, 0, os.SEEK_SET)
    finally:
        lib.seccomp_release(ctx)


def _command(tool: Literal["pdfinfo", "pdftotext"], info: int, policy: int, deadline: float) -> list[str]:
    binary = _trusted("/usr/bin/" + tool)
    # Inspect only the fixed, system-owned parser. Bind each library at its loader path.
    deps = subprocess.check_output(  # noqa: S603 - fixed system ldd on a trusted binary
        [_trusted("/usr/bin/ldd"), binary],
        cwd="/",
        env={"PATH": "/usr/bin", "LC_ALL": "C"},
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        timeout=deadline - monotonic(),
        text=True,
    )
    args = [
        _trusted("/usr/bin/prlimit"),
        "--as=268435456",
        "--cpu=3",
        "--core=0",
        "--fsize=0",
        "--",
        _trusted("/usr/bin/bwrap"),
        "--unshare-all",
        "--unshare-user",
        "--disable-userns",
        "--die-with-parent",
        "--clearenv",
        "--chdir",
        "/",
        "--info-fd",
        str(info),
        "--seccomp",
        str(policy),
    ]
    for path in sorted({binary, *re.findall(r"(?<!\S)(/\S+)", deps)}):
        args.extend(("--ro-bind", _trusted(path), path))
    return [*args, "--remount-ro", "/", "--", binary]


def _ready(fd: int, deadline: float) -> None:
    # Bubblewrap can write the closing brace of its flat status object separately.
    data = bytearray()
    while not data.rstrip().endswith(b"}"):
        if len(data) == 4096:
            raise ValueError
        remaining = deadline - monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            raise TimeoutError
        chunk = os.read(fd, 4096 - len(data))
        if not chunk:
            raise ValueError
        data.extend(chunk)
    report = json.loads(data)
    if not isinstance(report, dict):
        raise ValueError
    for name in ("mnt", "pid", "net"):
        other = report.get(name + "-namespace")
        if type(other) is not int or other <= 0 or other == Path("/proc/self/ns", name).stat().st_ino:
            raise ValueError


def _exchange(proc: subprocess.Popen[bytes], data: bytes, limit: int, deadline: float) -> bytes:
    if not proc.stdin or not proc.stdout or not proc.stderr:
        raise ValueError
    readers = [proc.stdout.fileno(), proc.stderr.fileno()]
    writers = [proc.stdin.fileno()]
    payload = memoryview(data)
    output = bytearray()
    while readers:
        ready, writable, _ = select.select(readers, writers, [], max(0, deadline - monotonic()))
        if monotonic() >= deadline:
            raise TimeoutError
        for fd in ready:
            chunk = os.read(fd, min(8192, limit - len(output) + 1))
            if not chunk:
                readers.remove(fd)
            elif fd == proc.stderr.fileno() or len(output) + len(chunk) > limit:
                raise ValueError
            output.extend(chunk)
        if writable:
            payload = payload[os.write(writable[0], payload[:4096]) :]
            if not payload:
                writers.clear()
                proc.stdin.close()
    if payload or proc.wait(timeout=deadline - monotonic()):
        raise ValueError
    return bytes(output)


def _sandbox_worker(
    data: bytes,
    page: int | None,
    limit: int,
    deadline: float,
    *,
    build_command: CommandBuilder = _command,
    write_filter: Callable[[int], None] = _filter,
) -> bytes:
    with ExitStack() as stack:
        policy = os.memfd_create("policy")
        stack.callback(os.close, policy)
        write_filter(policy)
        read, write = os.pipe()
        stack.callback(os.close, read)
        with os.fdopen(write, "wb"):
            tool: Literal["pdfinfo", "pdftotext"] = "pdfinfo" if page is None else "pdftotext"
            args = build_command(tool, write, policy, deadline)
            if page is not None:
                args.extend(["-f", str(page), "-l", str(page), "-layout", "-nopgbrk", "-enc", "UTF-8", "-"])
            proc = subprocess.Popen(  # noqa: S603 - fixed system tools and numeric page only
                [*args, "-"],
                cwd="/",
                env={},
                start_new_session=True,
                pass_fds=(write, policy),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        with proc:
            try:
                _ready(read, deadline)
                return _exchange(proc, data, limit, deadline)
            finally:
                if proc.returncode is None:
                    with suppress(ProcessLookupError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()


def _pages(info: bytes) -> int:
    encryption = re.findall(rb"^Encrypted:(.*)$", info, re.MULTILINE)
    pages = re.findall(rb"^Pages:(.*)$", info, re.MULTILINE)
    if len(encryption) != 1 or encryption[0].strip() != b"no" or len(pages) != 1:
        raise ValueError
    if not re.fullmatch(rb"\s*[1-9][0-9]{0,8}", pages[0]):
        raise ValueError
    return int(pages[0])


def _matches(output: bytes, prefix: str, expected: str) -> bool:
    text = output.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    if "\ufffd" in text or text.count(prefix) != 1:
        return False
    lines = text.split("\n")
    wanted = prefix + " " + expected
    return any(
        line == wanted and (i + 1 == len(lines) or not lines[i + 1].strip()) for i, line in enumerate(lines)
    )


def check_pdf(
    path: Path,
    rule: tuple[int, str, str] | None = None,
    page_limit: int = 20,
    *,
    worker: Worker = _sandbox_worker,
) -> str:
    deadline = monotonic() + 5
    if not path.is_absolute() or not 1 <= page_limit <= 100:
        raise ValueError
    with regular_file(path) as fd, os.fdopen(fd, "rb", closefd=False) as stream:
        meta = os.fstat(fd)
        if meta.st_nlink != 1 or meta.st_size <= 0:
            raise ValueError
        if meta.st_size > INPUT_LIMIT:
            return "BLOCKED over-limit (5 MiB)"
        data = stream.read(INPUT_LIMIT + 1)
        if len(data) != meta.st_size or os.fstat(fd).st_mtime_ns != meta.st_mtime_ns:
            raise ValueError
        if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
            raise ValueError
    info = worker(data, None, OUTPUT_LIMIT, deadline)
    pages = _pages(info)
    if pages > page_limit:
        return f"pages={pages} BLOCKED over-limit"
    if rule is None:
        return f"pages={pages}"
    page, prefix, expected = rule
    if not 1 <= page <= pages:
        return f"pages={pages} BLOCKED"
    with suppress(*FAILURES):
        output = worker(data, page, OUTPUT_LIMIT - len(info), deadline)
        if _matches(output, prefix, expected):
            return f"pages={pages} MATCH"
    return f"pages={pages} BLOCKED"


def _ask(prompt: str) -> str:
    print(prompt, end=" ", flush=True)
    line = sys.stdin.readline(4097)
    print()
    if not line.endswith("\n") or len(line.encode()) >= 4096 or not line[:-1].isprintable():
        raise ValueError
    return line[:-1]


def _inputs() -> tuple[Path, tuple[int, str, str] | None, int]:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError
    fd = sys.stdin.fileno()
    before = termios.tcgetattr(fd)
    hidden = before.copy()
    hidden[3] &= ~(termios.ECHO | termios.ECHONL)
    try:
        termios.tcsetattr(fd, termios.TCSAFLUSH, hidden)
        if termios.tcgetattr(fd)[3] & termios.ECHO:
            raise ValueError
        path = Path(_ask("Absolute PDF path (input hidden)"))
        limit = int(_ask("Maximum document pages (1–100, Enter for 20)") or "20")
        number = _ask("Page to check, or press Enter for count only")
        if not number:
            return path, None, limit
        if (
            _ask("Verified single column and a complete one-line label with no continuation? Type yes")
            != "yes"
        ):
            return path, None, limit
        prefix = _ask("Label including punctuation, without the separating space")
        expected = _ask("Exact expected text after one space")
        if not all(s and s.strip() == s and "  " not in s for s in (prefix, expected)):
            raise ValueError
        return path, (int(number), prefix, expected), limit
    finally:
        termios.tcsetattr(fd, termios.TCSAFLUSH, before)


def _interrupted(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def pdf_check(*, worker: Worker = _sandbox_worker) -> int:
    result = "BLOCKED"
    with ExitStack() as stack:
        for sig in (signal.SIGHUP, signal.SIGTERM):
            stack.callback(signal.signal, sig, signal.signal(sig, _interrupted))
        with suppress(KeyboardInterrupt, *FAILURES):
            result = check_pdf(*_inputs(), worker=worker)
    print(result)
    return int("BLOCKED" in result)
