"""Cold path only. Run with an isolated system Python before trusting plugin storage."""

import base64
import csv
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from email.parser import BytesHeaderParser
from pathlib import Path
from typing import Any

# Full lock digests for 0.1.12 back to 0.1.9, all sharing exactly this runtime.
LEGACY_KEY = "ccee0047b7b1a0dc0387d9e747e130c432227d1d93e95de0443c1ff0b3bcfa26"
LEGACY = (
    "b37dae927554f3ee71a644cc46fd81327bb6c408494b1c44894bcbc64dbf7fd1",
    "dc5760d53b0f6fbe57384954eaaea5e0c4960360f7f7bb4d121d07c11e23b57e",
    "ea333b1dbc0e26718cd25bcbb990868446f086e75e9b8bc0b4992ccfe99751c5",
    "67da37cac7b7e3eaab270dd037b761e369a32e69867355474aaf1252a0b91a7e",
)
SCRIPTS = {
    "activate",
    "activate.bat",
    "activate.csh",
    "activate.fish",
    "activate.nu",
    "activate.ps1",
    "activate.xsh",
    "activate_this.py",
    "deactivate.bat",
    "pydoc.bat",
}
PACKAGE_PERMISSIONS = (
    "Check Python and package permissions. Remove group and other write access (chmod go-w). "
    "Retry /dokimos:setup."
)
PLATFORM = f"{os.uname().sysname}-{os.uname().machine}"
ROOT = Path(__file__).resolve().parents[2]


def require(ok: bool) -> None:
    if not ok:
        raise ValueError("Invalid runtime")


def check_path(path: Path, directory: bool = False) -> None:
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
    sticky = directory and info.st_uid == 0 and bool(info.st_mode & stat.S_ISVTX)
    require(info.st_uid in (0, os.getuid()))
    if not sticky and info.st_mode & 0o022:
        raise PermissionError("Shared write access")


def release(lock: str) -> dict[str, Any]:
    record: dict[str, Any] = json.loads((ROOT / "lib/dokimos/runtime.json").read_bytes())
    require(record["lock"] == lock == hashlib.sha256((ROOT / "uv.lock").read_bytes()).hexdigest())
    require(record["project"] == hashlib.sha256((ROOT / "pyproject.toml").read_bytes()).hexdigest())
    return record


def interpreter(folder: Path, project: Path) -> str:
    """The verifier can be newer than the base interpreter of an existing environment."""
    check_path(folder / "pyvenv.cfg")
    cfg = dict(
        line.split(" = ", 1) for line in (folder / "pyvenv.cfg").read_text().splitlines() if " = " in line
    )
    require(cfg.get("include-system-site-packages", "false") == "false")
    binary = folder / "bin/python"
    base = binary.resolve(strict=True)
    require(not base.is_relative_to(project) and not base.is_relative_to(folder.parent))
    require(bool(re.fullmatch(r"python3\.\d+", base.name)))
    for parent in base.parents:
        check_path(parent, True)
    check_path(base)
    home = Path(cfg["home"]).resolve(strict=True)
    for parent in (home, *home.parents):
        check_path(parent, True)
    require(not home.is_relative_to(project) and not home.is_relative_to(folder.parent))
    require(not (home.parent / "pyvenv.cfg").exists() and not (base.parent.parent / "pyvenv.cfg").exists())
    require(
        home == base.parent or any((home / n).resolve() == base for n in (base.name, "python3", "python"))
    )
    # Inspect only the trusted base, with site initialization disabled.
    version = subprocess.check_output(  # noqa: S603
        [base, "-ISB", "-c", "import sys; print(sys.implementation.cache_tag)"],
        text=True,
        stderr=subprocess.DEVNULL,
        timeout=5,
    ).strip()
    match = re.fullmatch(r"cpython-3(\d+)", version)
    if not match or int(match[1]) < 12:
        raise ValueError("Unsupported Python")
    minor = "3." + match[1]
    require(".".join(cfg["version_info"].split(".")[:2]) == minor)
    return minor


def compatible(wheel: Path, minor: str) -> bool:
    tag = "cp" + minor.replace(".", "")
    for line in wheel.read_text().splitlines():
        if not line.startswith("Tag: "):
            continue
        python, abi, platform = line[5:].split("-")
        if platform != "any" and not any(
            part.startswith(("linux", "manylinux", "musllinux")) and part.endswith("_" + os.uname().machine)
            for part in platform.split(".")
        ):
            continue
        if python in ("py3", tag) and abi in ("none", tag):
            return True
        if abi == "abi3" and python.startswith("cp3") and int(python[2:]) <= int(tag[2:]):
            return True
    return False


def distribution(folder: Path, site: Path, dist: Path, minor: str) -> set[Path]:
    """Verify recorded bytes, including scripts and headers relative to site-packages."""
    check_path(dist, True)
    record = dist / "RECORD"
    check_path(record)
    found = set()
    with record.open(newline="", encoding="utf-8") as stream:
        for name, digest, size in csv.reader(stream):
            path = Path(os.path.normpath(site / name))
            require(
                not Path(name).is_absolute()
                and (
                    path.is_relative_to(site)
                    or path.parent == folder / "bin"
                    or path.is_relative_to(folder / "include")
                )
            )
            require(path.resolve(strict=True) == path and path not in found)
            check_path(path)
            found.add(path)
            if path == record and not digest:
                continue
            require(not size or int(size) == path.stat().st_size)
            with path.open("rb") as f:
                actual = hashlib.file_digest(f, "sha256").digest()
            require(digest == "sha256=" + base64.urlsafe_b64encode(actual).decode().rstrip("="))
    require({record, dist / "METADATA", dist / "WHEEL"} <= found and compatible(dist / "WHEEL", minor))
    return found


def verify(folder: Path, project: Path, packages: dict[str, str], *, installing: bool = False) -> str:
    check_path(folder, True)
    require(folder.stat().st_uid == os.getuid())
    if not installing:
        check_path(folder / ".ready")
    check_path(folder / "bin", True)
    minor = interpreter(folder, project)
    site = folder / "lib" / ("python" + minor) / "site-packages"
    for directory in (folder / "lib", site.parent, site):
        check_path(directory, True)
    recorded = set()
    for name, version in packages.items():
        dist = site / (name.replace("-", "_") + "-" + version + ".dist-info")
        recorded.update(distribution(folder, site, dist, minor))
        with (dist / "METADATA").open("rb") as stream:
            metadata = BytesHeaderParser().parse(stream)
        names = [re.sub("[-_.]+", "-", n.lower()) for n in metadata.get_all("Name", [])]
        require(names == [name] and metadata.get_all("Version") == [version])
    for path in site.rglob("*"):
        check_path(path, path.is_dir())
        require(path.is_dir() or path in recorded)
    for path in (folder / "bin").iterdir():
        if path.name in {"python", "python3", "python" + minor}:
            require(path.resolve(strict=True) == (folder / "bin/python").resolve(strict=True))
        else:
            check_path(path)
            require(path.name in SCRIPTS or path in recorded)
    return "cp" + minor.replace(".", "")


def stamp(folder: Path) -> str:
    # Use the launcher's stat for both sides. Some versions round fractional epoch seconds.
    paths = [folder / name for name in (".", "bin", "bin/python", ".ready", "pyvenv.cfg")]
    value = subprocess.check_output(  # noqa: S603 - fixed metadata fields and absolute paths
        [shutil.which("stat") or "stat", "-L", "--printf=%d:%i:%f:%u:%s:%z/", *paths],
        text=True,
        env={**os.environ, "LC_ALL": "C", "TZ": "UTC"},
        stderr=subprocess.DEVNULL,
        timeout=5,
    ).rstrip("\n")
    require(value.count("/") == len(paths) and "\n" not in value)
    return value


def publish(folder: Path, key: str, abi: str) -> None:
    path = folder.parent / f"verified-{key}-{PLATFORM}-{abi}"
    identity = stamp(folder)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        tmp.write(f"{folder.name}\n{identity}\n")
    Path(tmp.name).replace(path)


def select(data: Path, project: Path, mode: str, lock: str) -> str:
    record = release(lock)
    key = record["fingerprint"]
    candidates = []
    for path in sorted(data.glob(f"verified-{key}-{PLATFORM}-cp3*")):
        try:
            info = path.lstat()
            require(
                info.st_mode == stat.S_IFREG | 0o600 and info.st_uid == os.getuid() and info.st_nlink == 1
            )
            name, previous = path.read_text().splitlines()
            require(bool(re.fullmatch("runtime-[a-z0-9_-]+", name)))
            folder = data / name
            if folder.is_symlink():
                continue
            candidates.append(folder)
            if mode == "run" and not any((folder / p).is_symlink() for p in ("bin", ".ready", "pyvenv.cfg")):
                if stamp(folder) == previous:
                    return name
        except (ValueError, OSError, subprocess.SubprocessError):
            continue
    if key == LEGACY_KEY:
        candidates.extend(data / ("runtime-" + digest) for digest in LEGACY)
    unsafe = False
    for folder in dict.fromkeys(candidates):
        if folder.is_symlink():
            raise ValueError("Linked runtime")
        if not folder.exists():
            continue
        try:
            abi = verify(folder, project, record["packages"])
        except PermissionError:
            unsafe = True
            continue
        except (ValueError, OSError, KeyError, csv.Error, subprocess.SubprocessError):
            continue
        if mode != "--check":
            publish(folder, key, abi)
        return folder.name if mode == "run" else "READY"
    if unsafe:
        raise SystemExit(PACKAGE_PERMISSIONS)
    if mode == "--check":
        return f"APPROVAL_REQUIRED {lock}"
    if mode != "--install":
        raise SystemExit("Run /dokimos:setup to prepare the plugin.")
    # Never relocate an environment. Its entry points contain absolute paths.
    folder = Path(tempfile.mkdtemp(prefix="runtime-", dir=data))
    release(lock)
    status = subprocess.run(  # noqa: S603 - only the approved, frozen package set
        [
            shutil.which("uv") or "uv",
            "sync",
            "--frozen",
            "--no-dev",
            "--no-install-project",
            "--no-build",
            "--no-python-downloads",
            "--system-certs",
        ],
        cwd=ROOT,
        env={**os.environ, "UV_PROJECT_ENVIRONMENT": str(folder)},
        stdout=sys.stderr,
        check=False,
    )
    if status.returncode:
        raise SystemExit(status.returncode)
    try:
        abi = verify(folder, project, record["packages"], installing=True)
    except PermissionError:
        raise SystemExit(PACKAGE_PERMISSIONS) from None
    require(release(lock) == record)
    (folder / ".ready").touch(exist_ok=False)
    publish(folder, key, abi)
    return "READY"


def main() -> None:
    data, project, mode, approval, lock = sys.argv[1:]
    root = Path(data)
    if mode == "--install" and approval != lock:
        raise SystemExit("Packages changed. Repeat /dokimos:setup for approval.")
    project_root = Path(project).resolve()
    require(root.resolve() == root and not root.is_relative_to(project_root))
    for parent in root.parents:
        if parent.exists():
            try:
                check_path(parent, True)
            except PermissionError:
                raise SystemExit(
                    "Remove group and other write access on plugin data parents (chmod go-w)."
                ) from None
    if not root.exists():
        release(lock)
        if mode == "--check":
            print(f"APPROVAL_REQUIRED {lock}")
            return
        if mode != "--install":
            raise SystemExit("Run /dokimos:setup to prepare the plugin.")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(root.resolve(strict=True) == root and root.stat().st_uid == os.getuid())
    check_path(root, True)
    descriptor = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        print(select(root, project_root, mode, lock))
    finally:
        os.close(descriptor)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, csv.Error, subprocess.SubprocessError):
        sys.exit("Check the installed Dokimos files and private plugin data permissions. Run /dokimos:setup.")
