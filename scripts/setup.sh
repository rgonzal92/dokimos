#!/bin/sh
set -eu
CDPATH='' cd -P "$(dirname "$0")/.."
exec env -u NODE_OPTIONS -u NODE_PATH node scripts/setup.ts "$@"
