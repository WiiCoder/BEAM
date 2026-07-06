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
STAGING_DIR="$(mktemp -d "${TMPDIR:-/tmp}/beam-build.XXXXXX")"
STAGING_BUILD="$STAGING_DIR/build"
STAGING_DIST="$STAGING_DIR/dist"
STAGING_APP="$STAGING_DIST/BEAM.app"
FINAL_APP="dist/BEAM.app"
LSREGISTER="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"

cleanup() {
  rm -rf "$STAGING_DIR"
}
trap cleanup EXIT

echo "==> 清理旧产物"
rm -rf build "$FINAL_APP"
mkdir -p dist

echo "==> py2app 打包 ${BEAM_ARCH:+(arch=$BEAM_ARCH)}"
"$PYTHON" packaging/setup.py py2app "${ARCH_FLAG[@]}" "$@" \
  --bdist-base "$STAGING_BUILD" \
  --dist-dir "$STAGING_DIST"

if [ ! -d "$STAGING_APP" ]; then
  echo "✗ py2app 未生成 $STAGING_APP" >&2
  exit 1
fi

if [ ! -s "$STAGING_APP/Contents/Resources/BEAM.icns" ]; then
  echo "✗ 打包产物缺少应用图标: Contents/Resources/BEAM.icns" >&2
  exit 1
fi

echo "==> 发布到 dist/BEAM.app"
rm -rf "$FINAL_APP"
mv "$STAGING_APP" "$FINAL_APP"

echo "==> ad-hoc 签名"
codesign --force --deep --sign - "$FINAL_APP"
codesign --verify --deep --strict "$FINAL_APP" && echo "    签名校验通过"

# Finder can cache a generic/blank icon if it observes a partially-built bundle.
# The app is published only after it is complete; touching and re-registering it
# nudges LaunchServices to read the final Info.plist and icns immediately.
touch "$FINAL_APP"
if [ -x "$LSREGISTER" ]; then
  "$LSREGISTER" -f "$FINAL_APP" >/dev/null 2>&1 || true
fi

echo
echo "==> 架构: $(lipo -archs "$FINAL_APP/Contents/MacOS/python" 2>/dev/null || echo unknown)"
echo "完成: $FINAL_APP"
echo "安装: 把 dist/BEAM.app 拖进「应用程序」即可（签名随包，移动后仍有效）。"
echo "首次启动会请求「控制 System Events」权限（窗口置前功能用），点允许。"
