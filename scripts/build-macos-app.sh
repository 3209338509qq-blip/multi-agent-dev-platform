#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="${1:-$ROOT/dist}"
APP_DIR="$OUT_DIR/MADP.app"

rm -rf "$APP_DIR"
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
  <string>1.2.0</string>
  <key>CFBundleVersion</key>
  <string>120</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
</dict>
</plist>
PLIST

cat > "$APP_DIR/Contents/MacOS/MADP" <<LAUNCHER
#!/usr/bin/env bash
set -euo pipefail
osascript -e 'tell application "Terminal" to do script "cd \"$ROOT\" && ./scripts/start.sh"' -e 'tell application "Terminal" to activate'
LAUNCHER

chmod +x "$APP_DIR/Contents/MacOS/MADP"
echo "已生成 macOS 桌面应用：$APP_DIR"
echo "可将其拖入 /Applications 或桌面直接双击启动。"
