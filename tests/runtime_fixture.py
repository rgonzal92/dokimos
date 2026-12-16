"""Synthetic wheel metadata. Use the existing test interpreter, never install packages."""

import base64
import hashlib
import json
import os
import sys
import sysconfig
from pathlib import Path


def fake_runtime(folder: Path, root: Path) -> str:
    previous = os.umask(0o077)
    try:
        return _populate(folder, root)
    finally:
        os.umask(previous)


def _populate(folder: Path, root: Path) -> str:
    binary = Path(sys.executable).resolve()
    minor = f"3.{sys.version_info.minor}"
    (folder / "bin").mkdir(parents=True, exist_ok=True)
    (folder / "bin/python").symlink_to(binary)
    (folder / "bin/activate.xsh").touch()
    (folder / "pyvenv.cfg").write_text(
        f"home = {binary.parent}\nversion_info = {minor}\ninclude-system-site-packages = false\n"
    )
    site = folder / "lib" / ("python" + minor) / "site-packages"
    data = json.loads((root / "lib/dokimos/runtime.json").read_text())
    for i, (name, version) in enumerate(data["packages"].items()):
        dist = site / (name.replace("-", "_") + "-" + version + ".dist-info")
        dist.mkdir(parents=True)
        files = {
            dist / "METADATA": f"Name: {name.upper().replace('-', '_')}\nVersion: {version}\n",
            dist / "WHEEL": "Tag: py3-none-any\n",
            dist / "INSTALLER": "uv",
            dist / "REQUESTED": "",
        }
        if i == 0:
            files[site / "fixture.pth"] = sysconfig.get_path("purelib") + "\n"
        rows = []
        for path, body in files.items():
            path.write_text(body)
            digest = base64.urlsafe_b64encode(hashlib.sha256(body.encode()).digest()).decode().rstrip("=")
            rows.append(f"{path.relative_to(site)},sha256={digest},{len(body.encode())}\n")
        (dist / "RECORD").write_text("".join(rows) + f"{dist.name}/RECORD,,\n")
    return "cp" + minor.replace(".", "")


def prepared_runtime(data: Path, root: Path) -> None:
    from dokimos.bootstrap import publish

    folder = data / "runtime-test"
    if not folder.exists():
        abi = fake_runtime(folder, root)
        (folder / ".ready").touch(mode=0o600)
        key = json.loads((root / "lib/dokimos/runtime.json").read_text())["fingerprint"]
        publish(folder, key, abi)


if __name__ == "__main__":
    fake_runtime(Path(os.environ["UV_PROJECT_ENVIRONMENT"]), Path.cwd())
