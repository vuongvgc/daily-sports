#!/usr/bin/env bash
set -euo pipefail

# Cài đặt Telegram Approval Bot tự chạy ngầm mỗi khi mở máy Mac (macOS launchd)
PLIST_PATH="$HOME/Library/LaunchAgents/com.docvibongda.telegrambot.plist"
WORKDIR="/Users/vuongdo/diff-daily"
PYTHON_BIN="$WORKDIR/.venv/bin/python"
LOG_OUT="$WORKDIR/fb_football/output/telegram_bot.log"
LOG_ERR="$WORKDIR/fb_football/output/telegram_bot.err.log"

mkdir -p "$HOME/Library/LaunchAgents" "$WORKDIR/fb_football/output"

cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.docvibongda.telegrambot</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PYTHON_BIN</string>
    <string>-u</string>
    <string>-m</string>
    <string>fb_football.src.main</string>
    <string>telegram-bot</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$WORKDIR</string>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>$LOG_OUT</string>
  <key>StandardErrorPath</key>
  <string>$LOG_ERR</string>
</dict>
</plist>
EOF

launchctl unload "$PLIST_PATH" 2>/dev/null || true
launchctl load "$PLIST_PATH"

echo "✅ Đã cài tự động chạy Telegram Bot khi mở máy Mac!"
echo "   Plist: $PLIST_PATH"
echo "   Log:   $LOG_OUT"
echo "   Muốn tắt: launchctl unload $PLIST_PATH"
