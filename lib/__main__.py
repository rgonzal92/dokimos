"""Run the installed plugin's own code with its isolated Python dependencies."""

import sys

if sys.flags.no_site and len(sys.argv) == 4 and sys.argv[1] == "--standby":
    import asyncio

    from dokimos.surface.standby import run

    asyncio.run(run(sys.argv[2], sys.argv[3]))
    raise SystemExit

from dokimos.surface.cli import main

if len(sys.argv) == 4 and sys.argv[1] == "--shared-owner":
    from dokimos.browser.shared import bootstrap
    from dokimos.surface import build_info

    raise SystemExit(bootstrap(int(sys.argv[2]), int(sys.argv[3]), build_info()))

raise SystemExit(main("scripts/dokimos <data-dir> <project-dir>"))
