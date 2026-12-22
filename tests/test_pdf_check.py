"""Private terminal and parser boundaries, using only synthetic files."""

import json
import os
import select
import shutil
import signal
import subprocess
import sys
import termios
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from time import monotonic
from typing import Any

import pytest
from playwright.sync_api import sync_playwright

from dokimos.surface import pdf_check as pdf
from mcp_client import plugin_command
from synthetic_app import system_browser


@pytest.fixture
def sample(tmp_path: Path) -> Path:
    path = tmp_path / "private input.pdf"
    path.write_bytes(b"%PDF-1.7\nsynthetic\n%%EOF")
    return path


@pytest.mark.parametrize(
    "text",
    [
        b"Code: PLAN-40",
        b"Code: PLAN-4   Other: yes",
        b"Code: PLAN-4 ",
        b"Code: PLAN-4\n0",
        b"Code: PLAN-4\nmore words",
        b"Code: PLAN-4\n\nCode: PLAN-4",
        b"Code: PLAN-\n4",
        b"Code: plan-4",
        b"Other Code: PLAN-4",
        b"Code: PLAN-4\xef\xbf\xbd",
        b"",
    ],
)
def test_no_ambiguous_match(sample: Path, text: bytes) -> None:
    def worker(_data: bytes, page: int | None, _limit: int, _deadline: float) -> bytes:
        return b"Pages: 1\nEncrypted: no" if page is None else text

    assert pdf.check_pdf(sample, (1, "Code:", "PLAN-4"), worker=worker) == "pages=1 BLOCKED"


@pytest.mark.parametrize(
    "info",
    [
        b"Pages: 2\nEncrypted: yes (no password)",
        b"Pages: 1\nPages: 2\nEncrypted: no",
        b"Pages: 1\nEncrypted: no\nEncrypted: yes",
        b"Pages: 0\nEncrypted: no",
        b"Pages: 2",
    ],
)
def test_unsupported_info(sample: Path, info: bytes) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - pdf_check rejects with a bare ValueError by design
        pdf.check_pdf(sample, None, worker=lambda *_: info)


def test_untrusted_input(sample: Path) -> None:
    folder = sample.parent
    link = folder / "linked"
    link.symlink_to(sample)
    parent = folder / "parent"
    parent.symlink_to(folder)
    fifo = folder / "pipe"
    os.mkfifo(fifo)
    hardlink = folder / "hard"
    hardlink.hardlink_to(sample)

    def never(*_: object) -> bytes:
        raise AssertionError("worker must not run on untrusted input")

    for path in (link, parent / sample.name, folder, fifo, hardlink, Path("relative.pdf")):
        with pytest.raises((ValueError, OSError)):
            pdf.check_pdf(path, None, worker=never)
    sample = folder / "large.pdf"
    sample.write_bytes(b"%PDF-" + b"x" * pdf.INPUT_LIMIT + b"%%EOF")
    assert pdf.check_pdf(sample, worker=never) == "BLOCKED over-limit (5 MiB)"
    for data in (b"%PDF-1.7", b"wrong"):
        path = folder / "bad"
        path.write_bytes(data)
        with pytest.raises(ValueError):  # noqa: PT011 - pdf_check rejects with a bare ValueError by design
            pdf.check_pdf(path, None, worker=never)


def test_one_copy_page_and_limits(sample: Path) -> None:
    original = sample.read_bytes()
    record = b"Title: private\nPages: 2\nEncrypted: no\n"
    calls = []

    def run(data: bytes, page: int | None, limit: int, deadline: float) -> bytes:
        assert data == original and deadline > monotonic()
        calls.append((page, limit))
        if page is None:
            sample.write_bytes(b"changed")
            return record
        return b"Header\r\nCode: PLAN-4\r\n\r\nFooter"

    assert pdf.check_pdf(sample, (2, "Code:", "PLAN-4"), worker=run) == "pages=2 MATCH"
    assert calls == [(None, pdf.OUTPUT_LIMIT), (2, pdf.OUTPUT_LIMIT - len(record))]
    sample.write_bytes(original)
    assert pdf.check_pdf(sample, (3, "Code:", "PLAN-4"), worker=run) == "pages=2 BLOCKED"


@contextmanager
def terminal() -> Iterator[tuple[int, int]]:
    master, slave = os.openpty()
    try:
        with (
            os.fdopen(os.dup(slave), "r") as reader,
            os.fdopen(os.dup(slave), "w") as writer,
            pytest.MonkeyPatch.context() as patch,
        ):
            patch.setattr(sys, "stdin", reader)
            patch.setattr(sys, "stdout", writer)
            yield master, slave
    finally:
        os.close(master)
        os.close(slave)


def _reply(master: int, *answers: str) -> bytes:
    assert select.select([master], [], [], 4)[0]
    prompt = os.read(master, 4096)
    os.write(master, ("\n".join(answers) + "\n").encode())
    return prompt


def _drain(master: int) -> bytes:
    chunks: list[bytes] = []
    timeout = 1.0
    deadline = monotonic() + 2.0
    while (remaining := deadline - monotonic()) > 0 and select.select(
        [master], [], [], min(timeout, remaining)
    )[0]:
        chunk = os.read(master, 4096)
        if not chunk:
            break
        chunks.append(chunk)
        timeout = 0.05
    return b"".join(chunks)


@pytest.mark.parametrize(
    ("pages", "limit", "code", "shown"),
    [(2, "", 0, b"pages=2 MATCH"), (25, "30", 0, b"pages=25 MATCH"), (25, "200", 1, b"BLOCKED")],
)
def test_hidden_prompts(sample: Path, pages: int, limit: str, code: int, shown: bytes) -> None:
    def worker(_data: bytes, page: int | None, _limit: int, _deadline: float) -> bytes:
        return f"Pages: {pages}\nEncrypted: no".encode() if page is None else b"Code: PRIVATE"

    with terminal() as (master, slave), ThreadPoolExecutor(1) as pool:
        before = termios.tcgetattr(slave)
        future = pool.submit(_reply, master, str(sample), limit, "2", "yes", "Code:", "PRIVATE")
        assert pdf.pdf_check(worker=worker) == code
        sys.stdout.flush()
        output = future.result() + _drain(master)
        assert shown in output and (b"MATCH" in output) == (code == 0)
        assert not any(x in output for x in (b"PRIVATE", b"Code:", os.fsencode(sample)))
        assert before == termios.tcgetattr(slave)


def test_no_echo_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    with terminal() as (_, slave):
        before = termios.tcgetattr(slave)
        with monkeypatch.context() as patch:
            patch.setattr(termios, "tcsetattr", lambda *args: None)
            with pytest.raises(ValueError):  # noqa: PT011 - pdf_check rejects with a bare ValueError by design
                pdf._inputs()

        def interrupt(prompt: str) -> str:
            assert not termios.tcgetattr(slave)[3] & termios.ECHO
            pdf._interrupted(signal.SIGTERM, None)
            raise AssertionError

        monkeypatch.setattr(pdf, "_ask", interrupt)
        assert pdf.pdf_check() == 1
        assert before == termios.tcgetattr(slave)


def test_launcher_refuses_redirects_and_arguments(tmp_path: Path) -> None:
    command = [*plugin_command(tmp_path)[:-1], "pdf-check"]
    for args in ([], ["/private/hidden.pdf"]):
        result = subprocess.run(  # noqa: S603 - fixture launcher with isolated workspace
            [*command, *args], cwd=tmp_path, input=b"secret", capture_output=True, timeout=5
        )
        assert result.returncode == 1 and result.stdout.startswith(b"BLOCKED")
        assert b"hidden" not in result.stdout and not result.stderr
    assert not (tmp_path / ".dokimos").exists()


@pytest.mark.parametrize(
    "outcome",
    ["ok", "split", "truncated", "oversize", "isolation", "silent", "stall", "warning", "flood", "fail"],
)
def test_worker_boundaries(outcome: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Exercise the real pipe and reaper with a synthetic child, never a PDF parser."""
    children: list[subprocess.Popen[bytes]] = []
    popen = subprocess.Popen

    def spawn(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        child: subprocess.Popen[bytes] = popen(*args, **kwargs)
        children.append(child)
        return child

    def command(tool: str, info: int, policy: int, deadline: float) -> list[str]:
        record = {
            key + "-namespace": Path("/proc/self/ns", key).stat().st_ino + int(outcome != "isolation")
            for key in ("pid", "mnt", "net")
        }
        code = f"""
import os,sys,time
kind={outcome!r}
if kind=='silent': time.sleep(10)
status={json.dumps(record).encode()!r}
if kind=='oversize': os.write({info}, b' '*4096)
os.write({info},status[:-1])
if kind=='truncated': sys.exit(0)
if kind=='split': time.sleep(0.05)
os.write({info},status[-1:])
sys.stdin.buffer.read()
if kind=='stall': time.sleep(10)
if kind=='warning': sys.stderr.write('private diagnostic')
if kind=='fail': sys.exit(1)
sys.stdout.write('x'*50000 if kind=='flood' else 'ok')
"""
        return [sys.executable, "-IS", "-c", code]

    monkeypatch.setattr(subprocess, "Popen", spawn)
    deadline = monotonic() + (0.4 if outcome in ("stall", "silent") else 4)
    if outcome in ("ok", "split"):
        assert (
            pdf._sandbox_worker(
                b"x" * 9000, 1, 3, deadline, build_command=command, write_filter=lambda _: None
            )
            == b"ok"
        )
    else:
        with pytest.raises((TimeoutError, ValueError)):
            pdf._sandbox_worker(
                b"fixture", None, 3, deadline, build_command=command, write_filter=lambda _: None
            )
    assert len(children) == 1 and children[0].returncode is not None


def test_sandbox_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    def dependencies(*args: object, **kwargs: object) -> str:
        return "/lib64/ld-system.so => /usr/lib/ld-system.so (0x00)"

    assert pdf._trusted("/usr/bin/true")
    monkeypatch.setattr(subprocess, "check_output", dependencies)
    monkeypatch.setattr(pdf, "_trusted", lambda path: path)
    args = pdf._command("pdfinfo", 4, 5, monotonic() + 4)
    assert args[-1] == "/usr/bin/pdfinfo"
    assert {
        "--disable-userns",
        "--unshare-all",
        "--clearenv",
        "--seccomp",
        "--die-with-parent",
        "--cpu=3",
        "--as=268435456",
        "/lib64/ld-system.so",
        "/usr/lib/ld-system.so",
    }.issubset(args)
    assert "--bind" not in args and "--share-net" not in args


def test_real_sandboxed_pdf(tmp_path: Path) -> None:
    if not all(shutil.which(name) for name in ("bwrap", "pdfinfo", "pdftotext")):
        pytest.skip("Optional local PDF tools unavailable")
    # Some CI hosts forbid the unprivileged namespaces needed by Bubblewrap.
    probe = subprocess.run(
        [
            "/usr/bin/bwrap",
            "--unshare-all",
            "--unshare-user",
            "--disable-userns",
            "--info-fd",
            "1",
            "--",
            "/absent",
        ],
        capture_output=True,
        timeout=3,
        cwd="/",
        env={},
    )
    if not probe.stdout and b"namespace" in probe.stderr:
        pytest.skip("Host does not allow user namespaces")
    path = tmp_path / "private name.pdf"
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=system_browser())
        page = browser.new_page()
        page.set_content('<p>Private header</p><p style="break-before:page">Code: PLAN-4</p>')
        page.pdf(path=path)
        assert pdf.check_pdf(path, None) == "pages=2"
        assert pdf.check_pdf(path, (2, "Code:", "PLAN-4")) == "pages=2 MATCH"
        assert pdf.check_pdf(path, (1, "Code:", "PLAN-4")) == "pages=2 BLOCKED"
        assert pdf.check_pdf(path, (2, "Code:", "PLAN-40")) == "pages=2 BLOCKED"
        browser.close()
    assert list(tmp_path.iterdir()) == [path]
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-invalid\n%%EOF")
    with pytest.raises(ValueError):  # noqa: PT011 - pdf_check rejects with a bare ValueError by design
        pdf.check_pdf(broken, None)


def test_optional_process_filter(monkeypatch: pytest.MonkeyPatch) -> None:
    arch = os.uname().machine
    candidates = (
        Path("/usr/lib/libseccomp.so.2"),
        Path("/usr/lib64/libseccomp.so.2"),
        Path(f"/usr/lib/{arch}-linux-gnu/libseccomp.so.2"),
    )
    with os.fdopen(os.memfd_create("policy"), "rb") as stream:
        if any(p.exists() for p in candidates):
            pdf._filter(stream.fileno())
            assert stream.read(1)
        else:
            with pytest.raises(ValueError):  # noqa: PT011 - pdf_check rejects with a bare ValueError by design
                pdf._filter(stream.fileno())

    # Simulate an ARM64 kernel where fork/vfork do not exist and only clone/clone3 resolve.
    import ctypes
    from types import SimpleNamespace

    added: list[int] = []
    syscalls = {b"clone": 220, b"clone3": 435}

    def add_rule(_ctx: object, _action: int, number: int, _count: int) -> int:
        added.append(number)
        return 0

    def export_bpf(_ctx: object, fd: int) -> int:
        os.write(fd, b"bpf")
        return 0

    fake = SimpleNamespace(
        seccomp_init=lambda _action: 1,
        seccomp_release=lambda _ctx: None,
        seccomp_syscall_resolve_name=lambda name: syscalls.get(name, -1),
        seccomp_rule_add=add_rule,
        seccomp_export_bpf=export_bpf,
    )
    monkeypatch.setattr(ctypes, "CDLL", lambda _: fake)
    monkeypatch.setattr(pdf, "_trusted", lambda p: p)
    monkeypatch.setattr(Path, "exists", lambda self: self.as_posix() == "/usr/lib64/libseccomp.so.2")
    with os.fdopen(os.memfd_create("policy-arm"), "rb") as stream:
        pdf._filter(stream.fileno())
        assert stream.read() == b"bpf"
    assert added == [220, 435]
    syscalls.pop(b"clone3")
    with os.fdopen(os.memfd_create("policy-missing"), "rb") as stream, pytest.raises(ValueError):  # noqa: PT011 - pdf_check rejects with a bare ValueError by design
        pdf._filter(stream.fileno())


def test_text_timeout_preserves_only_count(sample: Path) -> None:
    def parser(_data: bytes, page: int | None, _limit: int, _deadline: float) -> bytes:
        if page is None:
            return b"Pages: 1\nEncrypted: no"
        raise TimeoutError("private text")

    assert pdf.check_pdf(sample, (1, "Label:", "test"), worker=parser) == "pages=1 BLOCKED"


@pytest.mark.parametrize("pages", [20, 21, 25, 100, 101])
def test_page_limits(sample: Path, pages: int) -> None:
    calls = []

    def worker(_: bytes, page: int | None, limit: int, deadline: float) -> bytes:
        calls.append(page)
        return f"Pages: {pages}\nEncrypted: no".encode() if page is None else b"Flake: North"

    expected = f"pages={pages}"
    assert pdf.check_pdf(sample, worker=worker) == expected + (" BLOCKED over-limit" if pages > 20 else "")
    assert calls == [None]
    result = pdf.check_pdf(sample, (3, "Flake:", "North"), 100, worker=worker)
    assert result == expected + (" MATCH" if pages <= 100 else " BLOCKED over-limit")
    assert calls == ([None, None, 3] if pages <= 100 else [None, None])
