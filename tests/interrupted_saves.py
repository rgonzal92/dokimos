"""Stop a plan save partway through, in a child process that runs `run(args)` from the given program."""

import signal
import subprocess
import sys

# Ends the process without cleanup at the first file event whose arguments name `target`.
_CRASH = """
import os, sys
event, target = sys.argv[1:3]
creating = False
def created(frame, event, fn):
    if creating and event == "c_return" and fn is os.open:
        os._exit(9)
def stop(name, args):
    global creating
    if event == "created" and name == "open" and args[2] & os.O_EXCL and str(args[0]).endswith(target):
        creating = True
    if name == event and (args[1] == target if event == "os.rename" else target in " ".join(map(str, args))):
        os._exit(9)
sys.addaudithook(stop)
if event == "created":
    sys.setprofile(created)
if event == "short":
    import resource, signal
    signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
    resource.setrlimit(resource.RLIMIT_FSIZE, (20, 20))
sys.exit(run(sys.argv[3:]))
"""
# Raises at each listed target in turn, and checks that every one was reached.
_FAIL = """
import os, sys
targets = sys.argv[1].split(",")
def interrupt(event, args):
    if not targets and sys.argv[1].endswith(",readonly") and event == "os.remove":
        raise OSError("read only")
    if targets == ["journal"] and event == "open" and "report.jsonl" in str(args[0]):
        targets.pop()
        with open(".dokimos/plans/pay.md", "w") as note:
            note.write("while starting")
        raise OSError("disk full")
    if targets == ["stage"]:
        if event == "os.rename" and args[1] != ".dokimos-staging":
            raise AssertionError("published before staging both files")
        if event == "open" and args[2] & os.O_EXCL and str(args[0]).endswith(".note"):
            targets.pop()
            raise OSError("disk full")
    elif event == "os.rename" and targets and targets[0] == "after:" + str(args[1]):
        targets.pop()
    elif event == "os.rename" and targets and args[1] == targets[0]:
        targets.pop(0)
        if targets == ["readonly"]:
            targets.pop()
        raise OSError("disk full")
def stop(frame, event, fn):
    if not targets and event == "c_return" and fn is os.rename:
        sys.setprofile(None)
        raise KeyboardInterrupt
sys.addaudithook(interrupt)
if sys.argv[1].startswith("after:"):
    sys.setprofile(stop)
try:
    status = run(sys.argv[2:])
except KeyboardInterrupt:
    if not sys.argv[1].startswith("after:"):
        raise
    status = 1
else:
    if sys.argv[1].startswith("after:"):
        raise AssertionError("interruption lost")
sys.exit(2 if targets else status)
"""


def _child(code: str, *args: str) -> subprocess.CompletedProcess[str]:
    command = [sys.executable, "-B", "-c", code, *args]
    return subprocess.run(command, capture_output=True, text=True, timeout=30)  # noqa: S603 - this interpreter


def crash(program: str, event: str, target: str, *args: str) -> None:
    result = _child(program + _CRASH, event, target, *args)
    expected = -signal.SIGXFSZ if event == "short" else 9
    assert result.returncode == expected, result.stdout + result.stderr


def interrupted(program: str, target: str, *args: str) -> str:
    result = _child(program + _FAIL, target, *args)
    assert result.returncode == 1 and "Traceback" not in result.stderr, result.stdout + result.stderr
    return result.stderr
