#!/usr/bin/env bash
set -euo pipefail
script_dir=$(cd -- "$(dirname -- "$0")" && pwd)

# Python may not be installed yet when Homebrew asks for confirmation.
bootstrap_language() {
  local root="$PWD" lang="" saved="" system_locale="${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}"
  while (( $# )); do
    case "$1" in
      --lang) lang=${2:-} ;;
      --lang=*) lang=${1#*=} ;;
      --workbench) root=${2:-} ;;
      --workbench=*) root=${1#*=} ;;
    esac
    shift
  done
  if [[ -r "$root/.local/setup-language" ]]; then
    read -r saved < "$root/.local/setup-language" || true
    [[ "$saved" == en || "$saved" == zh ]] || saved=""
  fi
  case "${lang:-${saved:-$system_locale}}" in
    zh|zh[_.-]*|ZH|ZH[_.-]*) echo zh ;;
    *) echo en ;;
  esac
}

case "$(uname -s)" in
  Linux)
    if ! command -v python3.12 >/dev/null || ! python3.12 -c 'import ensurepip' >/dev/null 2>&1; then
      sudo apt-get update
      sudo apt-get install -y python3.12 python3.12-venv
    fi
    ;;
  Darwin)
    export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"
    if ! command -v python3.12 >/dev/null; then
      /bin/bash "$script_dir/tools/ensure-homebrew.sh" "$(bootstrap_language "$@")"
      brew install python@3.12
      export PATH="$(brew --prefix python@3.12)/bin:$PATH"
    fi
    ;;
  *)
    if [[ "$(bootstrap_language "$@")" == zh ]]; then
      echo '请在 Ubuntu 或 macOS 上运行，Windows 使用 setup-workbench.ps1。' >&2
    else
      echo 'Run this script on Ubuntu or macOS. On Windows, use setup-workbench.ps1.' >&2
    fi
    exit 1 ;;
esac
exec python3.12 "$script_dir/tools/setup_workbench.py" "$@"
