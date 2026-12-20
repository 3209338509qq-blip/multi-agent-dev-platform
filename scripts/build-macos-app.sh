#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="${1:-$ROOT/dist}"
APP_DIR="$OUT_DIR/MADP.app"

if [[ -L "$APP_DIR" || -L "$APP_DIR/Contents" || -L "$APP_DIR/Contents/MacOS" ]]; then
  echo "输出目录不能是符号链接"
  exit 1
fi
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"

cat > "$APP_DIR/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>zh_CN</string>
  <key>CFBundleDisplayName</key>
  <string>MADP 工作台</string>
  <key>CFBundleExecutable</key>
  <string>MADP</string>
  <key>CFBundleIdentifier</key>
  <string>dev.madp.workbench</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>MADP</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>1.6.0</string>
  <key>CFBundleVersion</key>
  <string>160</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
</dict>
</plist>
PLIST

{
  printf '%s\n' '#!/bin/bash' 'set -euo pipefail'
  printf 'launcher=%q\n' "$ROOT/scripts/MADP.command"
  echo 'exec /usr/bin/open -a Terminal "$launcher"'
} > "$APP_DIR/Contents/MacOS/MADP"

chmod +x "$APP_DIR/Contents/MacOS/MADP"
echo "已生成 macOS 桌面应用：$APP_DIR"
echo "可将其拖入 /Applications 或桌面直接双击启动。"
