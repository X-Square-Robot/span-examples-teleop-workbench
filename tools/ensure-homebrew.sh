#!/usr/bin/env bash
set -euo pipefail

if command -v brew >/dev/null || [[ -x /opt/homebrew/bin/brew ]]; then
  exit 0
fi

if [[ "${1:-en}" == zh ]]; then
  echo "安装此依赖需要 Homebrew。安装器可能提示输入 Mac 管理员密码。"
  prompt="现在运行 Homebrew 官方安装器？[y/N] "
  retry="可在 https://brew.sh/ 安装 Homebrew 后重试。"
else
  echo "Homebrew is required. The installer may ask for your Mac administrator password."
  prompt="Run the official Homebrew installer now? [y/N] "
  retry="Install Homebrew from https://brew.sh/ and try again."
fi
read -r -p "$prompt" answer
case "$answer" in
  y|Y) ;;
  *) echo "$retry"; exit 1 ;;
esac

installer=$(mktemp)
trap 'rm -f "$installer"' EXIT
/usr/bin/curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh -o "$installer"
/bin/bash "$installer"
test -x /opt/homebrew/bin/brew || command -v brew >/dev/null
