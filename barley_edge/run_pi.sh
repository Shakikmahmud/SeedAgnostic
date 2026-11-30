#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if [[ ! -x .venv/bin/python ]]; then
  echo "Run bash install_pi.sh first."
  exit 1
fi
exec .venv/bin/python edge.py serve
