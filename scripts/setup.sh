#!/bin/sh
# Run from a stable checkout. The launcher points back to its virtual environment.
set -eu
CDPATH='' cd -P "$(dirname "$0")/.."
launcher="$HOME/.local/bin/dokimos"
target="$PWD/.venv/bin/dokimos"
if [ -e "$launcher" ] || [ -L "$launcher" ]; then
    if [ ! -L "$launcher" ] || [ "$(readlink "$launcher")" != "$target" ]; then
        echo "An existing $launcher points elsewhere. No changes made." >&2
        exit 1
    fi
fi
UV_NATIVE_TLS=true PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 uv sync --frozen --native-tls
test -x "$target"
mkdir -p "$HOME/.local/bin"
if [ ! -L "$launcher" ]; then
    ln -s "$target" "$launcher"
fi
echo "Dokimos ready. Run dokimos init in your application folder."
case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) echo "Add $HOME/.local/bin to PATH before starting Claude Code." ;;
esac
