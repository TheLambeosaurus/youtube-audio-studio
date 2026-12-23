#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

if [[ -f ".env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source ".env"
  set +a
fi

PORT="${PORT:-8765}"
HOST="${HOST:-127.0.0.1}"

if ! command -v ffmpeg >/dev/null 2>&1 && [[ ! -x /opt/homebrew/bin/ffmpeg ]]; then
  echo "FFmpeg is required to extract audio and embed cover art."
  echo "  macOS : brew install ffmpeg"
  echo "  Ubuntu: sudo apt install ffmpeg"
  echo "  Win   : winget install Gyan.FFmpeg"
  exit 1
fi

if ! command -v deno >/dev/null 2>&1 && [[ ! -x /opt/homebrew/bin/deno ]] && [[ ! -x "${HOME}/.deno/bin/deno" ]]; then
  echo "Tip: Install deno (brew install deno) so yt-dlp can solve YouTube JS challenges and avoid HTTP 403 errors."
fi

echo "Starting YouTube Audio Studio (web UI for yt-dlp) at http://${HOST}:${PORT}"

if command -v uv >/dev/null 2>&1; then
  if [[ ! -d ".venv" ]]; then
    echo "Installing Python dependencies with uv..."
    uv sync --no-dev
  fi
  exec uv run uvicorn server:app \
    --host "${HOST}" \
    --port "${PORT}" \
    --no-access-log \
    --proxy-headers \
    --forwarded-allow-ips="127.0.0.1,::1"
elif command -v python3 >/dev/null 2>&1; then
  if [[ ! -d ".venv" ]]; then
    echo "Creating Python virtual environment and installing dependencies..."
    python3 -m venv .venv
    .venv/bin/pip install --upgrade pip >/dev/null
    .venv/bin/pip install fastapi "uvicorn[standard]" "yt-dlp[default]" mutagen python-dotenv
  fi
  exec .venv/bin/uvicorn server:app \
    --host "${HOST}" \
    --port "${PORT}" \
    --no-access-log \
    --proxy-headers \
    --forwarded-allow-ips="127.0.0.1,::1"
else
  echo "Error: Python 3 or uv is required."
  echo "Install uv (recommended): curl -LsSf https://astral.sh/uv/install.sh | sh"
  exit 1
fi
