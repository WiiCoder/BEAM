#!/usr/bin/env bash
# Build a universal2 (Intel + Apple-silicon native) BEAM.app.
#
# Why this is separate: the project's main .venv is x86_64-only (it was created by
# an Intel Homebrew Python), so it can only emit x86_64 binaries. A universal2 app
# needs a universal2 interpreter AND universal2 dependency wheels. The python.org
# macOS installer ships a universal2 framework build, and pyobjc/pywebview publish
# universal2 wheels, so we make a dedicated venv from that interpreter and build with
# --arch universal2.
#
# One-time prerequisite — install the python.org universal2 Python 3.13:
#   1) Download:  https://www.python.org/downloads/macos/  (the "macOS 64-bit
#      universal2 installer" for the latest 3.13.x), or use the .pkg this repo's
#      assistant downloaded to scratch.
#   2) Install:   sudo installer -pkg /path/to/python-3.13.x-macos11.pkg -target /
#
# Then just run:  ./scripts/build-universal.sh
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

# Find a universal2 python.org interpreter.
PYU2="${BEAM_U2_PYTHON:-}"
if [ -z "$PYU2" ]; then
  for c in \
    /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 \
    /Library/Frameworks/Python.framework/Versions/3.12/bin/python3; do
    [ -x "$c" ] && PYU2="$c" && break
  done
fi

if [ -z "$PYU2" ] || ! lipo -archs "$PYU2" 2>/dev/null | grep -q arm64; then
  echo "✗ 未找到 universal2 的 Python（需含 arm64 切片）。" >&2
  echo "  当前候选: ${PYU2:-无}  archs: $(lipo -archs "${PYU2:-/usr/bin/false}" 2>/dev/null || echo n/a)" >&2
  echo "  请先安装 python.org 的 universal2 Python 3.13：" >&2
  echo "    https://www.python.org/downloads/macos/" >&2
  echo "    sudo installer -pkg <python-3.13.x-macos11.pkg> -target /" >&2
  echo "  装好后重跑本脚本（或用 BEAM_U2_PYTHON=/path/python3 指定）。" >&2
  exit 1
fi

echo "==> 使用 universal2 Python: $PYU2 ($(lipo -archs "$PYU2"))"

# Dedicated universal2 venv (kept apart from the x86_64 .venv).
if [ ! -x .venv-u2/bin/python ]; then
  echo "==> 创建 .venv-u2"
  "$PYU2" -m venv .venv-u2
fi
echo "==> 安装依赖（universal2 wheels）"
.venv-u2/bin/python -m pip install -q --upgrade pip
.venv-u2/bin/python -m pip install -q -r requirements.txt py2app

echo "==> 打 universal2 包"
BEAM_PYTHON=.venv-u2/bin/python BEAM_ARCH=universal2 ./scripts/build.sh "$@"
