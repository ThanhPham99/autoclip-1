#!/usr/bin/env bash
# Launch Redis, SQLite Drive sync, Ollama (GPU), Applio RVC v2 (GPU), Celery, AutoClip, and tunnel.
set -euo pipefail

REPO_DIR="${REPO_DIR:-/content/autoclip}"
DRIVE_ROOT="${DRIVE_ROOT:-/content/drive/MyDrive/AutoClip_Data}"
ENABLE_OLLAMA="${ENABLE_OLLAMA:-1}"
OLLAMA_DEFAULT_MODEL="${OLLAMA_DEFAULT_MODEL:-}"
ENABLE_APPLIO_RVC="${ENABLE_APPLIO_RVC:-1}"
APPLIO_DIR="${APPLIO_DIR:-/content/Applio}"
APPLIO_VENV="${APPLIO_VENV:-/content/venv-applio}"
TUNNEL_METHOD="${TUNNEL_METHOD:-cloudflare}"
NGROK_AUTHTOKEN="${NGROK_AUTHTOKEN:-}"

RUNTIME_DIR="/content/runtime"
PID_DIR="$RUNTIME_DIR/pids"
LOG_DIR="$RUNTIME_DIR/logs"
LOCAL_DB="$RUNTIME_DIR/autoclip.db"
DRIVE_DB="$DRIVE_ROOT/data/autoclip.db"

mkdir -p "$PID_DIR" "$LOG_DIR" "$DRIVE_ROOT/data" "$DRIVE_ROOT/ollama" \
         "$DRIVE_ROOT/data/rvc_models" "$DRIVE_ROOT/cache/huggingface" "$DRIVE_ROOT/cache/torch"

export AUTOCLIP_DATA_DIR="$DRIVE_ROOT/data"
export DATABASE_URL="sqlite:///$LOCAL_DB"
export REDIS_URL="redis://127.0.0.1:6379/0"
export OLLAMA_BASE_URL="http://127.0.0.1:11434/v1"
export OLLAMA_MODELS="$DRIVE_ROOT/ollama"
export OLLAMA_HOST="127.0.0.1:11434"
export OLLAMA_KEEP_ALIVE="${OLLAMA_KEEP_ALIVE:-2m}"
export APPLIO_API_URL="http://127.0.0.1:6969"
export APPLIO_DIR="$APPLIO_DIR"
export RVC_MODELS_DIR="$DRIVE_ROOT/data/rvc_models"
export HF_HOME="$DRIVE_ROOT/cache/huggingface"
export TORCH_HOME="$DRIVE_ROOT/cache/torch"
export PYTHONPATH="$REPO_DIR"
export ENVIRONMENT="production"
export DEBUG="false"
export PYTHONUNBUFFERED="1"

stop_pid() {
  local name="$1"
  local pidfile="$PID_DIR/$name.pid"
  if [ -f "$pidfile" ]; then
    local pid
    pid="$(cat "$pidfile" || true)"
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      kill "$pid" 2>/dev/null || true
      sleep 1
      kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$pidfile"
  fi
}

cleanup_on_exit() {
  echo ""
  echo "[start] Shutting down foreground tunnel & syncing SQLite DB to Google Drive..."
  python3 "$REPO_DIR/colab/sqlite_drive_sync.py" backup \
    --local-db "$LOCAL_DB" --drive-db "$DRIVE_DB" || true
}

# Clean up prior AutoClip daemons if cell is re-run
for svc in uvicorn celery applio ollama db-sync; do
  stop_pid "$svc"
done

# 1. Restore SQLite DB from Google Drive onto local SSD
python3 "$REPO_DIR/colab/sqlite_drive_sync.py" restore \
  --drive-db "$DRIVE_DB" --local-db "$LOCAL_DB"

# 2. Start Redis broker
if ! redis-cli ping >/dev/null 2>&1; then
  redis-server --daemonize yes --bind 127.0.0.1 --port 6379 --dir "$RUNTIME_DIR"
  for _ in $(seq 1 20); do
    if redis-cli ping >/dev/null 2>&1; then
      break
    fi
    sleep 0.5
  done
fi
redis-cli ping >/dev/null

# 3. Initialize / migrate database schema & seed initial DB on Drive if brand new
cd "$REPO_DIR"
python3 "$REPO_DIR/scripts/ops/init_database.py"
if [ ! -f "$DRIVE_DB" ]; then
  python3 "$REPO_DIR/colab/sqlite_drive_sync.py" backup \
    --local-db "$LOCAL_DB" --drive-db "$DRIVE_DB"
fi

# 4. Background SQLite -> Google Drive atomic watcher
python3 "$REPO_DIR/colab/sqlite_drive_sync.py" watch \
  --local-db "$LOCAL_DB" --drive-db "$DRIVE_DB" --interval 20 \
  >"$LOG_DIR/db-sync.log" 2>&1 &
echo $! > "$PID_DIR/db-sync.pid"

# 5. Ollama GPU service (models stored directly on Google Drive)
if [ "$ENABLE_OLLAMA" = "1" ]; then
  ollama serve >"$LOG_DIR/ollama.log" 2>&1 &
  echo $! > "$PID_DIR/ollama.pid"
  echo -n "[start] Waiting for Ollama..."
  for _ in $(seq 1 40); do
    if curl -fsS http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
      echo " ready"
      break
    fi
    sleep 0.5
  done
  if [ -n "$OLLAMA_DEFAULT_MODEL" ]; then
    if ! ollama list 2>/dev/null | awk 'NR>1 {print $1}' | grep -Fxq "$OLLAMA_DEFAULT_MODEL"; then
      echo "[start] Pulling Ollama model '$OLLAMA_DEFAULT_MODEL' onto Google Drive ($OLLAMA_MODELS)..."
      ollama pull "$OLLAMA_DEFAULT_MODEL"
    else
      echo "[start] Ollama model '$OLLAMA_DEFAULT_MODEL' already present on Drive."
    fi
  fi
fi

# 6. Applio RVC v2 GPU sidecar
if [ "$ENABLE_APPLIO_RVC" = "1" ]; then
  if [ -f /content/applio_server.py ] && [ -x "$APPLIO_VENV/bin/python" ]; then
    (
      cd /content
      "$APPLIO_VENV/bin/python" -m uvicorn applio_server:app --host 127.0.0.1 --port 6969
    ) >"$LOG_DIR/applio.log" 2>&1 &
    echo $! > "$PID_DIR/applio.pid"
    echo -n "[start] Waiting for Applio RVC v2..."
    for _ in $(seq 1 60); do
      if curl -fsS http://127.0.0.1:6969/health >/dev/null 2>&1; then
        echo " ready ($(curl -fsS http://127.0.0.1:6969/health))"
        break
      fi
      sleep 0.5
    done
  else
    echo "[start] Warning: Applio sidecar missing; run setup_colab.sh first." >&2
  fi
fi

# 7. Celery Worker
celery -A backend.core.celery_app worker \
  --loglevel=info --concurrency=2 -Q celery,processing,video,notification,upload \
  >"$LOG_DIR/celery.log" 2>&1 &
echo $! > "$PID_DIR/celery.pid"

# 8. AutoClip FastAPI + Web UI
python3 -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 \
  >"$LOG_DIR/autoclip.log" 2>&1 &
echo $! > "$PID_DIR/uvicorn.pid"

echo -n "[start] Waiting for AutoClip backend + Web UI..."
READY=0
for _ in $(seq 1 60); do
  if curl -fsS http://127.0.0.1:8000/api/v1/health/ >/dev/null 2>&1; then
    READY=1
    echo " ready!"
    break
  fi
  sleep 1
done

if [ "$READY" -ne 1 ]; then
  echo ""
  echo "[start] ERROR: AutoClip failed to start. Last 40 log lines:" >&2
  tail -n 40 "$LOG_DIR/autoclip.log" >&2 || true
  exit 1
fi

echo "============================================================"
echo "AutoClip is running on port 8000"
echo "Persistent Google Drive folder: $DRIVE_ROOT"
echo "  - Settings & Projects : $AUTOCLIP_DATA_DIR"
echo "  - Ollama Models       : $OLLAMA_MODELS"
echo "  - RVC Models (.pth)   : $RVC_MODELS_DIR"
echo "  - HuggingFace / Torch : $DRIVE_ROOT/cache"
echo "============================================================"

trap cleanup_on_exit INT TERM EXIT

if [ "$TUNNEL_METHOD" = "cloudflare" ]; then
  echo "[start] Opening Cloudflare quick tunnel (Ctrl+C / Stop button to end)..."
  cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8000 2>&1 | tee "$LOG_DIR/tunnel.log"
elif [ "$TUNNEL_METHOD" = "ngrok" ]; then
  if [ -z "$NGROK_AUTHTOKEN" ]; then
    echo "[start] ERROR: NGROK_AUTHTOKEN is required when TUNNEL_METHOD=ngrok" >&2
    exit 1
  fi
  python3 -m pip install -q pyngrok
  python3 - <<'PY'
import os, time
from pyngrok import ngrok
ngrok.set_auth_token(os.environ['NGROK_AUTHTOKEN'])
tunnel = ngrok.connect(8000, 'http')
print('Public AutoClip URL:', tunnel.public_url, flush=True)
while True:
    time.sleep(5)
PY
elif [ "$TUNNEL_METHOD" = "colab" ]; then
  # In colab mode the notebook cell opens the embedded iframe via google.colab.output.
  trap - INT TERM EXIT
  echo "[start] All background services started for Colab native proxy."
else
  echo "[start] Unknown TUNNEL_METHOD='$TUNNEL_METHOD'. Background services are running on 127.0.0.1:8000."
fi
