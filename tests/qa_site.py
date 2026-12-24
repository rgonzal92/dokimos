"""Disposable, single-job Wayline inputs. No scoring data belongs in the host."""

import json
import os
import re
import socket
import subprocess
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import Any

from playwright.sync_api import sync_playwright

from dokimos.core.files import read_regular

ACCOUNTS = {"Viewer": "Jordan Lee", "Dispatcher": "Riley Chen", "Administrator": "Sam Rivera"}


def account(role: str) -> str:
    if role not in ACCOUNTS:
        raise ValueError("unknown fictional role")
    return f"Account, {ACCOUNTS[role]}, {role}"


def seed(index: Path, role: str, minutes: int) -> None:
    account(role)
    if type(minutes) is not int or not 1 <= minutes <= 60:
        raise ValueError("invalid threshold")
    extra = "" if minutes == 5 else f"localStorage.setItem('offlineThreshold','{minutes}')"
    source = index.read_text()
    if source.count("<head>") != 1:
        raise ValueError("unexpected entry page")
    index.write_text(
        source.replace(
            "<head>",
            f"""<head>
        <script>if(window===top && !sessionStorage.started){{
          sessionStorage.started='1'
          if(location.search!=='?control') sessionStorage.setItem('wayline.demoRole','{role}')
        }}{extra}</script>""",
        )
    )


def reader(base: Path, key: str, ticket: str) -> Path:
    if key and not re.fullmatch(r"FLEET-10[1-9]", key):
        raise ValueError("unexpected practice ticket")
    adapter = base / "acli"
    response = json.dumps(
        dict(fields=dict(summary=ticket.partition("\n")[0], description=ticket, comment=[]))
    )
    adapter.write_text(
        "#!/usr/bin/python3\nimport sys\n"
        f"key={key!r}\n"
        "if not key or sys.argv[1:6]!=['jira','workitem','view',key,'--json']: sys.exit(1)\n"
        "if sys.argv[6:] not in ([],['--fields','summary,description,comment,issuetype,status,resolution'],"
        "['--fields','summary,description,comment,issuetype,status,resolution,issuelinks']): sys.exit(1)\n"
        f"print({response!r})\n"
    )
    adapter.chmod(0o700)
    return adapter


def controls(out: Path, role: str) -> None:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path="/usr/bin/chromium")
        for suffix in ("?control", ""):
            page = browser.new_page()
            page.goto("http://127.0.0.1:5173/devices" + suffix)
            if suffix:
                page.get_by_role("heading", name="Sign in to Haven Freight", exact=True).first.wait_for()
            else:
                page.get_by_role("button", name=account(role)).wait_for()
            page.screenshot(path=out / ("signed-out.png" if suffix else f"{role.lower()}.png"))
            page.close()
        browser.close()


@contextmanager
def serve(site: Path, out: Path, role: str) -> Iterator[tuple[subprocess.Popen[bytes], dict[str, str]]]:
    env = {**os.environ, "PATH": f"{site.parent}:/usr/bin", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}
    ports = (5173, 3100, 3200, 3300)
    for port in ports:
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", port))
    with subprocess.Popen([site / "node_modules/.bin/vite"], cwd=site, env=env) as server:  # noqa: S603 - trusted local Vite
        try:
            end = time.monotonic() + 30
            for port in ports:
                while server.poll() is None:
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=1):
                            break
                    except OSError:
                        if time.monotonic() >= end:
                            raise
                        time.sleep(0.1)
                else:
                    raise ValueError("isolated server stopped")
            controls(out, role)
            yield server, env
        finally:
            server.terminate()


GENERATE = re.compile(r"generate-(?:smoke|regression) (FLEET-10[1-9])")


def job_ticket(command: str) -> str:
    match = GENERATE.fullmatch(command)
    return match[1] if match else command.removeprefix("test ") if command.startswith("test ") else ""


def job_attempts(command: str) -> int:
    """Plans repeat three times to measure consistency. Every other job compares a first and second run."""
    return 3 if GENERATE.fullmatch(command) else 2


@dataclass(frozen=True)
class Job:
    command: str
    instructions: str
    role: str
    minutes: int = 5
    phone: bool = False

    def __post_init__(self) -> None:
        account(self.role)
        if not re.fullmatch(
            r"test FLEET-10[1-9]|bug-hunt (?:/devices|readThreshold|--diff [a-f0-9]{40})|"
            r"run \.dokimos/plans/selected\.md (?:D1 D2|D1|D2)|" + GENERATE.pattern,
            self.command,
        ):
            raise ValueError("unexpected practice workload")

    @property
    def ticket(self) -> str:
        return job_ticket(self.command)

    @property
    def attempts(self) -> int:
        return job_attempts(self.command)


def freeze_job(out: Path, job: Job, *, revision: str, build: str, ticket: str, plan: str) -> None:
    raw = json.dumps(dict(**asdict(job), revision=revision, build=build, ticket=ticket, plan=plan)).encode()
    with (out / "job.json").open("xb") as stream:
        stream.write(raw)
    (out / "job.sha256").write_text(sha256(raw).hexdigest())


def verify_job(out: Path) -> dict[str, Any]:
    raw = read_regular(out / "job.json", limit=1024 * 1024, private=False)
    if sha256(raw).hexdigest() != (out / "job.sha256").read_text():
        raise ValueError("frozen job changed")
    return dict(json.loads(raw))
