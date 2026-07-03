#!/usr/bin/env bash
# Build BEAM.app and ad-hoc sign it.
#
# py2app leaves the bundle unsigned; launching an unsigned bundle via Finder /
# Spotlight fails with 「应用程序"聚焦"没有权限打开"(null)"」. An ad-hoc signature
# (codesign --sign -) is enough to make LaunchServices launch it. The signature is
# stored inside the bundle, so it survives moving the app into /Applications.
#
# Usage:
#   ./scripts/build.sh                          # Intel-only build -> dist/BEAM.app
#   ./scripts/build.sh -A                       # alias/dev build (fast, this machine only)
#   BEAM_PYTHON=/path/python ./scripts/build.sh # build with a specific interpreter
#
# A universal2 build only works when $PYTHON itself is universal2 (e.g. the
# python.org installer) with universal2 dependency wheels — see scripts/build-universal.sh.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"
PYTHON="${BEAM_PYTHON:-.venv/bin/python}"
ARCH_FLAG=()
[ -n "${BEAM_ARCH:-}" ] && ARCH_FLAG=(--arch "${BEAM_ARCH}")

echo "==> 清理旧产物"
rm -rf build dist

echo "==> py2app 打包 ${BEAM_ARCH:+(arch=$BEAM_ARCH)}"
"$PYTHON" packaging/setup.py py2app "${ARCH_FLAG[@]}" "$@"

echo "==> ad-hoc 签名"
codesign --force --deep --sign - dist/BEAM.app
codesign --verify --deep --strict dist/BEAM.app && echo "    签名校验通过"

echo
echo "==> 架构: $(lipo -archs dist/BEAM.app/Contents/MacOS/python 2>/dev/null || echo unknown)"
echo "完成: dist/BEAM.app"
echo "安装: 把 dist/BEAM.app 拖进「应用程序」即可（签名随包，移动后仍有效）。"
echo "首次启动会请求「控制 System Events」权限（窗口置前功能用），点允许。"
