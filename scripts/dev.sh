#!/usr/bin/env bash
set -euo pipefail
export MADP_NO_OPEN=1 MADP_RELOAD=1
exec "$(dirname "$0")/start.sh"
