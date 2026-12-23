#!/usr/bin/env bash
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$APP_DIR"

TUNNEL_NAME="${TUNNEL_NAME:-youtube-audio-studio}"
PORT="${PORT:-8765}"
CF_DIR="${HOME}/.cloudflared"
CONFIG_FILE="${CF_DIR}/${TUNNEL_NAME}.yml"

if ! command -v cloudflared >/dev/null 2>&1; then
  echo "Error: cloudflared is not installed."
  echo "  macOS : brew install cloudflared"
  echo "  Linux : https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/"
  exit 1
fi

if [[ -f ".env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source ".env"
  set +a
fi

if [[ -z "${DASHBOARD_PASSWORD:-}" ]]; then
  GENERATED_PW="$(python3 -c 'import secrets; w=["studio","vinyl","pulse","tempo","chord","sound","track","wave","beat","echo","audio","deck"]; print(f"{secrets.choice(w)}-{secrets.choice(w)}-{secrets.randbelow(9000)+1000}")')"
  echo "No DASHBOARD_PASSWORD set in .env — generating one so your public dashboard is protected..."
  if [[ -f ".env" ]]; then
    printf "\nDASHBOARD_PASSWORD=%s\n" "$GENERATED_PW" >> .env
  else
    cat > .env <<EOF
DASHBOARD_PASSWORD=${GENERATED_PW}
PORT=${PORT}
SESSION_TTL_HOURS=168
MAX_CONCURRENT_DOWNLOADS=2
HOSTED_MODE=0
EOF
  fi
  chmod 600 .env
  DASHBOARD_PASSWORD="$GENERATED_PW"
  echo "  Saved passcode to ${APP_DIR}/.env -> ${DASHBOARD_PASSWORD}"
  echo "  (Restart ./start.sh so the server loads the new passcode.)"
fi

usage() {
  cat <<EOF
Expose YouTube Audio Studio on your own domain via Cloudflare Tunnel (free, automatic HTTPS, 0% web-host bandwidth).

Usage:
  ./setup-cloudflare.sh <subdomain.yourdomain.com>   Configure a permanent Cloudflare Tunnel on your domain
  ./setup-cloudflare.sh --run                        Start the configured tunnel in the foreground
  ./setup-cloudflare.sh --quick                      Start a temporary https://*.trycloudflare.com preview URL
EOF
}

if [[ $# -lt 1 ]]; then
  usage
  exit 1
fi

case "$1" in
  -h|--help)
    usage
    exit 0
    ;;
  --quick)
    echo "Starting temporary Cloudflare Quick Tunnel -> http://127.0.0.1:${PORT}"
    echo "Passcode protection from .env is active."
    exec cloudflared tunnel --url "http://127.0.0.1:${PORT}"
    ;;
  --run)
    if [[ ! -f "$CONFIG_FILE" ]]; then
      echo "No tunnel config found at ${CONFIG_FILE}."
      echo "Run: ./setup-cloudflare.sh <subdomain.yourdomain.com> first."
      exit 1
    fi
    echo "Starting Cloudflare Tunnel (${TUNNEL_NAME}) using ${CONFIG_FILE}..."
    exec cloudflared tunnel --config "$CONFIG_FILE" run "$TUNNEL_NAME"
    ;;
esac

HOSTNAME="$1"
if [[ ! "$HOSTNAME" =~ ^[A-Za-z0-9.-]+\.[A-Za-z]{2,}$ ]]; then
  echo "Invalid hostname: ${HOSTNAME}"
  echo "Example: ./setup-cloudflare.sh yt.yourdomain.com"
  exit 1
fi

mkdir -p "$CF_DIR"

if [[ ! -f "${CF_DIR}/cert.pem" ]]; then
  echo "Step 1/4: Logging in to Cloudflare (a browser window will open to select your domain)..."
  cloudflared tunnel login
else
  echo "Step 1/4: Using existing Cloudflare certificate (${CF_DIR}/cert.pem)."
fi

echo "Step 2/4: Ensuring named tunnel '${TUNNEL_NAME}' exists..."
TUNNEL_ID="$(cloudflared tunnel list --output json 2>/dev/null | python3 -c '
import json, sys
name = sys.argv[1]
try:
    items = json.load(sys.stdin) or []
except Exception:
    items = []
for item in items:
    deleted = item.get("deleted_at")
    if item.get("name") == name and (not deleted or str(deleted).startswith("0001-")):
        print(item.get("id", ""))
        break
' "$TUNNEL_NAME")"

if [[ -z "$TUNNEL_ID" ]]; then
  cloudflared tunnel create "$TUNNEL_NAME"
  TUNNEL_ID="$(cloudflared tunnel list --output json | python3 -c '
import json, sys
name = sys.argv[1]
for item in json.load(sys.stdin) or []:
    deleted = item.get("deleted_at")
    if item.get("name") == name and (not deleted or str(deleted).startswith("0001-")):
        print(item.get("id", ""))
        break
' "$TUNNEL_NAME")"
fi

if [[ -z "$TUNNEL_ID" ]]; then
  echo "Could not resolve tunnel ID for ${TUNNEL_NAME}."
  exit 1
fi
echo "  Tunnel ID: ${TUNNEL_ID}"

CRED_FILE="${CF_DIR}/${TUNNEL_ID}.json"
if [[ ! -f "$CRED_FILE" ]]; then
  echo "Expected credentials file not found: ${CRED_FILE}"
  exit 1
fi

echo "Step 3/4: Routing DNS ${HOSTNAME} -> tunnel ${TUNNEL_NAME}..."
cloudflared tunnel route dns --overwrite-dns "$TUNNEL_NAME" "$HOSTNAME"

echo "Step 4/4: Writing tunnel config to ${CONFIG_FILE}..."
cat > "$CONFIG_FILE" <<EOF
tunnel: ${TUNNEL_ID}
credentials-file: ${CRED_FILE}

ingress:
  - hostname: ${HOSTNAME}
    service: http://127.0.0.1:${PORT}
  - service: http_status:404
EOF
chmod 600 "$CONFIG_FILE"

echo ""
echo "Cloudflare Tunnel is configured!"
echo "  Public URL : https://${HOSTNAME}"
echo "  Origin     : http://127.0.0.1:${PORT}"
echo "  Config     : ${CONFIG_FILE}"
echo ""
echo "Start the tunnel now with:"
echo "  ./setup-cloudflare.sh --run"
