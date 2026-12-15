"""Keep numeric test measurements separate from the browser's data and pytest output."""

import os
from pathlib import Path


def record(event: str, **metrics: float) -> None:
    line = " ".join([event, *(f"{key}={value:.5g}" for key, value in metrics.items())])
    print(line)
    if path := os.environ.get("DOKIMOS_TEST_METRICS"):
        with Path(path).open("a") as stream:
            stream.write(line + "\n")
