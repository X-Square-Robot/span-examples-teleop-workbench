#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "$0")"
device_config=./.local/arms-local-linux.json
if [[ ! -f "$device_config" ]]; then
  device_config=./arms-local-linux.json
fi
if [[ ! -f "$device_config" ]]; then
  device_config=./config/arms-linux.example.json
fi
exec .venv/bin/python app.py --no-browser --device-config "$device_config" "$@"
