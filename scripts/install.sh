#!/usr/bin/env bash
# GHAanchor Linux / macOS 安装脚本
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "[1/3] 检查 Python..."
PY="${PYTHON:-python3}"
"$PY" -c 'import sys; assert sys.version_info >= (3, 9), "需要 Python 3.9+"'
"$PY" --version

echo "[2/3] 安装 ghanchor..."
if command -v pipx >/dev/null 2>&1; then
  pipx install --force . || "$PY" -m pip install --user --upgrade .
else
  "$PY" -m pip install --user --upgrade .
fi

echo "[3/3] 自检..."
if command -v ghanchor >/dev/null 2>&1; then
  ghanchor doctor
else
  "$PY" -m ghanchor doctor
fi

cat <<'EOF'

接下来：
  sudo ghanchor apply              # 选优并写入 hosts
  sudo ghanchor watch              # 前台守护
  ghanchor service install         # 注册 systemd / LaunchAgent 后台保活
  sudo ghanchor up --ephemeral     # 一键：hosts + 本地中继 + 守护，退出还原
EOF
