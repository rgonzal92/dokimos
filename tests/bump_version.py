"""Advance Dokimos versions together from the repository root."""

import argparse
import re
import shutil
import tempfile
from pathlib import Path

from check_release import (
    LOCK,
    MANIFEST,
    NODE_RUNTIME,
    NPM_LOCK,
    PACKAGE,
    PROJECT,
    RECORD,
    RUNTIME,
    read_version,
    runtime_record,
)

PREFIX = {
    PACKAGE: r'\A\{\s*"name":\s*"dokimos",\s*"version":\s*"',
    NPM_LOCK: r'"name":\s*"dokimos",\s*"version":\s*"',
    NODE_RUNTIME: r'^export const VERSION = "',
    MANIFEST: r'"version"\s*:\s*"',
    PROJECT: r'^version\s*=\s*"',
    LOCK: r'^name = "dokimos"\r?\nversion = "',
    RUNTIME: r'^__version__\s*=\s*"',
}


def bump(target: str, dry_run: bool) -> None:
    names = [name for name in PREFIX if name == MANIFEST or Path(name).exists() or Path(name).is_symlink()]
    for name in names:
        if Path(name).resolve(strict=True) != Path.cwd() / name or not Path(name).is_file():
            raise ValueError(f"expected a regular file at {name}")
    files = {name: Path(name).read_bytes().decode() for name in names}
    current = read_version(files, "working tree")
    old = ".".join(map(str, current))
    if target == "patch":
        target = f"{current[0]}.{current[1]}.{current[2] + 1}"
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", target):
        raise ValueError("use patch or a version like 1.2.3")
    proposed = {}
    for name in names:
        prefix = PREFIX[name]
        pattern = rf'({prefix}){re.escape(old)}"'
        proposed[name], count = re.subn(pattern, rf'\g<1>{target}"', files[name], flags=re.MULTILINE)
        if count != (2 if name == NPM_LOCK else 1):
            raise ValueError(f"unexpected version count in {name}")
    if read_version(proposed, "proposed files") <= current:
        raise ValueError("version must increase")
    record = Path(RECORD)
    if (
        record.resolve() != Path.cwd() / record
        or record.is_symlink()
        or (record.exists() and not record.is_file())
    ):
        raise ValueError("Expected a regular runtime record")
    if PROJECT in proposed:
        proposed[RECORD] = runtime_record(proposed)
    if not dry_run:
        # Prepare every file before replacing any. Keep originals for rollback on a failed rename.
        with tempfile.TemporaryDirectory(dir=".") as folder:
            replaced = []
            try:
                for name, content in proposed.items():
                    dest = Path(folder) / Path(name).name
                    if Path(name).exists():
                        shutil.copy2(name, dest.with_suffix(".backup"))
                    dest.write_bytes(content.encode())
                    if Path(name).exists():
                        shutil.copymode(name, dest)
                for name in proposed:
                    dest = Path(folder) / Path(name).name
                    dest.replace(name)
                    replaced.append((name, dest.with_suffix(".backup")))
            except BaseException:
                for name, backup in replaced:
                    if backup.exists():
                        backup.replace(name)
                    else:
                        Path(name).unlink()
                raise
    print(f"{old} -> {target} in {', '.join(proposed)}" + (" (preview)" if dry_run else ""))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", help="patch or an explicit higher version")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    try:
        bump(args.target, args.dry_run)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
