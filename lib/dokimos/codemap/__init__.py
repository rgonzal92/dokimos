"""Static application facts from local files. Source code is never executed."""

from datetime import UTC, datetime, timedelta

from dokimos import __version__
from dokimos.core.build import running_build

NON_CODE = frozenset(
    (
        "yaml yml md html csv xml txt gitignore csproj props wxs css scss ico jpg jpeg webp gif "
        "mts cts mjs cjs sh"
    ).split()
)


def map_metadata(saved_ms: int | None) -> str:
    saved = "unknown"
    if saved_ms is not None:
        when = datetime(1970, 1, 1, tzinfo=UTC) + timedelta(milliseconds=saved_ms)
        saved = when.isoformat(timespec="milliseconds")
    return f"saved={saved} version={__version__} build={running_build()}"
