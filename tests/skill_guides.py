"""Follow only mandatory conditional reads from the command's actual guide."""

import re
from pathlib import Path

READ = re.compile(r"read and follow `\$\{CLAUDE_PLUGIN_ROOT\}/skills/([\w/-]+\.md)` before ")


def guide_text(path: Path) -> str:
    def include(match: re.Match[str]) -> str:
        guide = path.parent.parent / match[1]
        body = guide.read_text()
        assert body.strip()
        return "\n" + body + "\n"

    return READ.sub(include, path.read_text())
