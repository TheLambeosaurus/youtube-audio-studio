#!/usr/bin/env bash
set -euo pipefail

SRC_DIR="$(cd "$(dirname "$0")" && pwd)"
RUNTIME_DIR="${RUNTIME_DIR:-${HOME}/.local/share/youtube-audio-studio}"
TUNNEL_NAME="${TUNNEL_NAME:-youtube-audio-studio}"
SERVICE_PREFIX="${SERVICE_PREFIX:-local.youtube-audio-studio}"
PORT="${PORT:-8765}"

LAUNCH_DIR="${HOME}/Library/LaunchAgents"
SERVER_LABEL="${SERVICE_PREFIX}.server"
TUNNEL_LABEL="${SERVICE_PREFIX}.tunnel"
SERVER_PLIST="${LAUNCH_DIR}/${SERVER_LABEL}.plist"
TUNNEL_PLIST="${LAUNCH_DIR}/${TUNNEL_LABEL}.plist"
LOG_DIR="${RUNTIME_DIR}/logs"
CLOUDFLARED_BIN="$(command -v cloudflared || echo /opt/homebrew/bin/cloudflared)"
UV_BIN="$(command -v uv || echo "${HOME}/.local/bin/uv")"
CONFIG_FILE="${HOME}/.cloudflared/${TUNNEL_NAME}.yml"

if [[ "${1:-}" == "--uninstall" ]]; then
  launchctl bootout "gui/$(id -u)" "$SERVER_PLIST" 2>/dev/null || true
  launchctl bootout "gui/$(id -u)" "$TUNNEL_PLIST" 2>/dev/null || true
  rm -f "$SERVER_PLIST" "$TUNNEL_PLIST"
  echo "Removed macOS LaunchAgents (${SERVER_LABEL}, ${TUNNEL_LABEL})."
  exit 0
fi

# Sync app runtime outside ~/Documents so macOS launchd is never blocked by Documents TCC permissions
mkdir -p "$RUNTIME_DIR" "$LOG_DIR" "$LAUNCH_DIR"
cp "${SRC_DIR}/server.py" "${SRC_DIR}/pyproject.toml" "${SRC_DIR}/uv.lock" "$RUNTIME_DIR/"
rm -rf "${RUNTIME_DIR}/static"
cp -R "${SRC_DIR}/static" "${RUNTIME_DIR}/static"
if [[ -f "${SRC_DIR}/.env" ]]; then
  cp "${SRC_DIR}/.env" "${RUNTIME_DIR}/.env"
  chmod 600 "${RUNTIME_DIR}/.env"
fi
if [[ -f "${SRC_DIR}/.session_secret" && ! -f "${RUNTIME_DIR}/.session_secret" ]]; then
  cp "${SRC_DIR}/.session_secret" "${RUNTIME_DIR}/.session_secret"
  chmod 600 "${RUNTIME_DIR}/.session_secret"
fi

echo "Syncing Python environment in ${RUNTIME_DIR}..."
(cd "$RUNTIME_DIR" && "$UV_BIN" sync --frozen --no-dev)

cat > "$SERVER_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${SERVER_LABEL}</string>
  <key>WorkingDirectory</key>
  <string>${RUNTIME_DIR}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${RUNTIME_DIR}/.venv/bin/uvicorn</string>
    <string>server:app</string>
    <string>--host</string>
    <string>127.0.0.1</string>
    <string>--port</string>
    <string>${PORT}</string>
    <string>--no-access-log</string>
    <string>--proxy-headers</string>
    <string>--forwarded-allow-ips=127.0.0.1,::1</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:${HOME}/.local/bin</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${LOG_DIR}/server.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/server.err.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)" "$SERVER_PLIST" 2>/dev/null || true
sleep 1
launchctl bootstrap "gui/$(id -u)" "$SERVER_PLIST"
echo "Installed and started server LaunchAgent: ${SERVER_LABEL}"

if [[ -f "$CONFIG_FILE" && -x "$CLOUDFLARED_BIN" ]]; then
  TUNNEL_TARGET="$(awk '/^tunnel:/ {print $2; exit}' "$CONFIG_FILE")"
  TUNNEL_TARGET="${TUNNEL_TARGET:-$TUNNEL_NAME}"
  cat > "$TUNNEL_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${TUNNEL_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>${CLOUDFLARED_BIN}</string>
    <string>tunnel</string>
    <string>--config</string>
    <string>${CONFIG_FILE}</string>
    <string>run</string>
    <string>${TUNNEL_TARGET}</string>
  </array>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>StandardOutPath</key>
  <string>${LOG_DIR}/tunnel.log</string>
  <key>StandardErrorPath</key>
  <string>${LOG_DIR}/tunnel.err.log</string>
</dict>
</plist>
EOF
  launchctl bootout "gui/$(id -u)" "$TUNNEL_PLIST" 2>/dev/null || true
  sleep 1
  launchctl bootstrap "gui/$(id -u)" "$TUNNEL_PLIST"
  echo "Installed and started tunnel LaunchAgent: ${TUNNEL_LABEL}"
else
  echo "Skipping tunnel LaunchAgent (no Cloudflare tunnel config at ${CONFIG_FILE})."
fi

echo "Runtime: ${RUNTIME_DIR}"
echo "Logs   : ${LOG_DIR}/"
echo "Remove : ./install-macos-services.sh --uninstall"
