"""Run the installed plugin's own code with its isolated Python dependencies."""

from dokimos.surface.cli import main

raise SystemExit(main("scripts/dokimos <data-dir> <project-dir>"))
