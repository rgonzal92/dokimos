"""Keep numeric test measurements separate from the browser's data and pytest output."""

import os
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path


def record(event: str, **metrics: float) -> None:
    line = " ".join([event, *(f"{key}={value:.5g}" for key, value in metrics.items())])
    print(line)
    if path := os.environ.get("DOKIMOS_TEST_METRICS"):
        with Path(path).open("a") as stream:
            stream.write(line + "\n")


def check_offline_status(
    mode: str,
    expected: str,
    clock: Callable[[], float] = time.perf_counter,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> None:
    cmd = Path(sys.executable).with_name("dokimos")
    start = clock()
    try:
        result = run([cmd, "auth", "status"], capture_output=True, text=True, timeout=2)
    finally:
        elapsed = clock() - start
        record(f"offline {mode} {expected.partition('.')[0]}", seconds=elapsed)
    assert elapsed < 0.1, f"offline status took {elapsed * 1000:.1f} ms"
    assert result.returncode == 1 and result.stdout.startswith(expected) and not result.stderr
