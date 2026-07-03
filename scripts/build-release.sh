#!/usr/bin/env bash
# Build both macOS release packages with architecture-specific names.
#
# Output:
#   dist/BEAM-macos-intel-v<version>.zip      # x86_64 Intel Macs only
#   dist/BEAM-macos-universal-v<version>.zip  # universal2: Intel + Apple silicon
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$ROOT_DIR"

VERSION="${BEAM_RELEASE_VERSION:-}"
if [ -z "$VERSION" ]; then
  VERSION="$(
    .venv/bin/python - <<'PY'
from pathlib import Path
import ast

tree = ast.parse(Path("packaging/setup.py").read_text(encoding="utf-8"))


class VersionVisitor(ast.NodeVisitor):
    def visit_Dict(self, node: ast.Dict) -> None:
        for key, value in zip(node.keys, node.values):
            if (
                isinstance(key, ast.Constant)
                and key.value == "CFBundleShortVersionString"
                and isinstance(value, ast.Constant)
            ):
                print(value.value)
                raise SystemExit(0)
        self.generic_visit(node)


VersionVisitor().visit(tree)
raise SystemExit("Could not find CFBundleShortVersionString in packaging/setup.py")
PY
  )"
fi

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/beam-release.XXXXXX")"
trap 'rm -rf "$WORK_DIR"' EXIT

app_archs() {
  lipo -archs dist/BEAM.app/Contents/MacOS/python 2>/dev/null || true
}

archive_variant() {
  local variant="$1"
  local label="$2"
  local archs
  archs="$(app_archs)"

  if [ ! -d dist/BEAM.app ]; then
    echo "✗ dist/BEAM.app 不存在，无法生成 $label 包。" >&2
    exit 1
  fi

  case "$variant" in
    intel)
      if [[ " $archs " != *" x86_64 "* || " $archs " == *" arm64 "* ]]; then
        echo "✗ Intel 包架构不正确: ${archs:-unknown}（期望仅 x86_64）。" >&2
        exit 1
      fi
      ;;
    universal)
      if [[ " $archs " != *" x86_64 "* || " $archs " != *" arm64 "* ]]; then
        echo "✗ universal 包架构不正确: ${archs:-unknown}（期望 x86_64 + arm64）。" >&2
        exit 1
      fi
      ;;
    *)
      echo "✗ unknown package variant: $variant" >&2
      exit 1
      ;;
  esac

  local package_dir="$WORK_DIR/BEAM-macos-$variant-v$VERSION"
  local zip_path="$WORK_DIR/BEAM-macos-$variant-v$VERSION.zip"
  rm -rf "$package_dir" "$zip_path"
  mkdir -p "$package_dir"
  cp -R dist/BEAM.app "$package_dir/BEAM.app"
  ditto -c -k --norsrc --keepParent "$package_dir" "$zip_path"
  echo "    $label: $(basename "$zip_path") (${archs:-unknown})"
}

echo "==> 构建 Intel-only 包（x86_64，仅 Intel Mac）"
BEAM_ARCH=x86_64 ./scripts/build.sh "$@"
archive_variant "intel" "Intel"

echo
echo "==> 构建 universal2 包（Intel + Apple silicon）"
./scripts/build-universal.sh "$@"
archive_variant "universal" "Universal"

echo
echo "==> 写入 release 产物"
rm -rf dist
mkdir -p dist
cp "$WORK_DIR"/BEAM-macos-*-v"$VERSION".zip dist/

echo "完成:"
printf "  %s\n" dist/BEAM-macos-*-v"$VERSION".zip
