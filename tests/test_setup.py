"""Exercise setup without installing packages into the developer's account."""

import os
import shutil
import subprocess
from pathlib import Path


def test_setup(tmp_path: Path) -> None:
    repo = tmp_path / "source tree"
    scripts = repo / "scripts"
    scripts.mkdir(parents=True)
    setup = scripts / "setup.sh"
    shutil.copy(Path(__file__).resolve().parents[1] / "scripts/setup.sh", setup)
    tools = tmp_path / "tools"
    tools.mkdir()
    uv = tools / "uv"
    uv.write_text("""#!/bin/sh
set -eu
test "$UV_NATIVE_TLS" = true
test "$PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD" = 1
test "$*" = "sync --frozen --native-tls"
mkdir -p .venv/bin
echo '#!/bin/sh' > .venv/bin/dokimos
chmod +x .venv/bin/dokimos
""")
    uv.chmod(0o700)
    env = {"HOME": str(tmp_path), "PATH": str(tools) + os.pathsep + os.defpath}
    launcher = tmp_path / ".local/bin/dokimos"
    for _ in range(2):
        subprocess.run([setup], env=env, cwd=tmp_path, check=True, capture_output=True)  # noqa: S603
        assert launcher.is_symlink() and launcher.resolve() == repo / ".venv/bin/dokimos"
    other = tmp_path / "other"
    existing = other / ".local/bin/dokimos"
    existing.parent.mkdir(parents=True)
    existing.write_text("preserve")
    result = subprocess.run([setup], env={**env, "HOME": str(other)}, cwd=tmp_path, capture_output=True)  # noqa: S603
    assert result.returncode == 1 and existing.read_text() == "preserve"
