#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "$0")"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
device_config=./.local/arms-local-mac.json
if [[ ! -f "$device_config" ]]; then
  device_config=./arms-local-mac.json
fi
if [[ ! -f "$device_config" ]]; then
  device_config=./config/arms-mac.example.json
fi
exec .venv/bin/python app.py --no-browser --device-config "$device_config" "$@"
