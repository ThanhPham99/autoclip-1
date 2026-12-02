#!/usr/bin/env bash
# Idempotent Google Colab environment installer with full Google Drive persistence.
set -euo pipefail

REPO_DIR="${REPO_DIR:-/content/autoclip}"
DRIVE_ROOT="${DRIVE_ROOT:-/content/drive/MyDrive/AutoClip_Data}"
ENABLE_OLLAMA="${ENABLE_OLLAMA:-1}"
ENABLE_APPLIO_RVC="${ENABLE_APPLIO_RVC:-1}"
APPLIO_DIR="${APPLIO_DIR:-/content/Applio}"
APPLIO_VENV="${APPLIO_VENV:-/content/venv-applio}"

echo "[setup] Repo: $REPO_DIR"
echo "[setup] Persistent Drive root: $DRIVE_ROOT"

# 1. Persistent directory tree on Google Drive
mkdir -p \
  "$DRIVE_ROOT/data/projects" \
  "$DRIVE_ROOT/data/uploads" \
  "$DRIVE_ROOT/data/temp" \
  "$DRIVE_ROOT/data/output" \
  "$DRIVE_ROOT/data/logs" \
  "$DRIVE_ROOT/data/rvc_models" \
  "$DRIVE_ROOT/data/sensevoice" \
  "$DRIVE_ROOT/data/whisper-models" \
  "$DRIVE_ROOT/applio_assets/embedders/contentvec" \
  "$DRIVE_ROOT/applio_assets/predictors" \
  "$DRIVE_ROOT/ollama" \
  "$DRIVE_ROOT/cache/huggingface" \
  "$DRIVE_ROOT/cache/torch" \
  "$DRIVE_ROOT/build_cache"

mkdir -p /content/runtime/pids /content/runtime/logs

# 2. Host aliases so any saved settings referencing Docker service hostnames keep working
if ! grep -qE '\bapplio\b.*\bollama\b|\bollama\b.*\bapplio\b' /etc/hosts 2>/dev/null; then
  printf '127.0.0.1 applio ollama redis\n' >> /etc/hosts
fi

# 3. Link $REPO_DIR/data -> $DRIVE_ROOT/data cleanly
if [ -L "$REPO_DIR/data" ]; then
  ln -sfn "$DRIVE_ROOT/data" "$REPO_DIR/data"
elif [ -d "$REPO_DIR/data" ]; then
  cp -rn "$REPO_DIR/data/." "$DRIVE_ROOT/data/" 2>/dev/null || true
  rm -rf "$REPO_DIR/data"
  ln -s "$DRIVE_ROOT/data" "$REPO_DIR/data"
else
  ln -s "$DRIVE_ROOT/data" "$REPO_DIR/data"
fi

# 4. System packages (ffmpeg, redis-server, audio libs, zstd)
NEED_APT=0
for cmd in ffmpeg redis-server zstd curl; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    NEED_APT=1
    break
  fi
done
if [ "$NEED_APT" -eq 1 ]; then
  echo "[setup] Installing system packages (ffmpeg, redis-server, libsndfile1, zstd)..."
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
    ffmpeg redis-server libsndfile1 libportaudio2 zstd curl ca-certificates git
fi

# 5. AutoClip Python dependencies
echo "[setup] Installing AutoClip Python requirements..."
python3 -m pip install -q -r "$REPO_DIR/requirements.txt"

# 6. Build frontend or restore cached dist bundle from Google Drive
COMMIT_SHA="$(git -C "$REPO_DIR" rev-parse --short HEAD 2>/dev/null || echo 'nogit')"
FRONTEND_CACHE="$DRIVE_ROOT/build_cache/frontend-${COMMIT_SHA}.tar.gz"

if [ -f "$FRONTEND_CACHE" ]; then
  echo "[setup] Restoring cached frontend bundle (${COMMIT_SHA}) from Google Drive..."
  rm -rf "$REPO_DIR/frontend/dist"
  mkdir -p "$REPO_DIR/frontend"
  tar -xzf "$FRONTEND_CACHE" -C "$REPO_DIR/frontend"
elif [ -f "$REPO_DIR/frontend/dist/index.html" ]; then
  echo "[setup] Using pre-built frontend/dist present in repo."
else
  echo "[setup] Building frontend (first run for commit ${COMMIT_SHA}; result will be cached on Drive)..."
  NODE_MAJOR="$(node -v 2>/dev/null | sed -E 's/^v([0-9]+).*/\1/' || echo 0)"
  if [ "${NODE_MAJOR:-0}" -lt 18 ]; then
    curl -fsSL https://deb.nodesource.com/setup_20.x | bash -
    apt-get install -y -qq nodejs
  fi
  (
    cd "$REPO_DIR/frontend"
    npm ci --no-audit --no-fund
    npm run build
  )
  tar -czf "$FRONTEND_CACHE" -C "$REPO_DIR/frontend" dist
  # Keep only the 3 newest cached frontend builds on Drive
  ls -1t "$DRIVE_ROOT/build_cache"/frontend-*.tar.gz 2>/dev/null | tail -n +4 | xargs -r rm -f
fi

# 7. Ollama (stored in $DRIVE_ROOT/ollama)
if [ "$ENABLE_OLLAMA" = "1" ]; then
  if ! command -v ollama >/dev/null 2>&1; then
    echo "[setup] Installing Ollama..."
    curl -fsSL https://ollama.com/install.sh | sh
  else
    echo "[setup] Ollama already installed: $(ollama --version 2>/dev/null || echo ok)"
  fi
fi

# 8. Applio RVC v2 GPU sidecar (venv isolated + assets cached on Drive)
if [ "$ENABLE_APPLIO_RVC" = "1" ]; then
  if [ ! -d "$APPLIO_DIR/.git" ]; then
    echo "[setup] Cloning IAHispano/Applio into $APPLIO_DIR..."
    git clone --depth 1 https://github.com/IAHispano/Applio.git "$APPLIO_DIR"
  fi

  # Symlink Applio predictor & embedder directories into Google Drive
  mkdir -p "$APPLIO_DIR/rvc/models"
  for sub in embedders predictors; do
    TARGET="$APPLIO_DIR/rvc/models/$sub"
    DRIVE_SUB="$DRIVE_ROOT/applio_assets/$sub"
    if [ -L "$TARGET" ]; then
      ln -sfn "$DRIVE_SUB" "$TARGET"
    elif [ -d "$TARGET" ]; then
      cp -rn "$TARGET/." "$DRIVE_SUB/" 2>/dev/null || true
      rm -rf "$TARGET"
      ln -s "$DRIVE_SUB" "$TARGET"
    else
      ln -s "$DRIVE_SUB" "$TARGET"
    fi
  done

  if [ ! -x "$APPLIO_VENV/bin/python" ]; then
    echo "[setup] Creating isolated Python 3.12 venv for Applio RVC v2 at $APPLIO_VENV..."
    if ! command -v uv >/dev/null 2>&1; then
      python3 -m pip install -q uv || true
    fi
    if command -v uv >/dev/null 2>&1; then
      uv venv --python 3.12 --seed "$APPLIO_VENV" || python3 -m venv "$APPLIO_VENV"
    else
      python3 -m venv "$APPLIO_VENV"
    fi
  fi

  if ! "$APPLIO_VENV/bin/python" -c "import torch, fastapi, uvicorn" >/dev/null 2>&1; then
    "$APPLIO_VENV/bin/pip" install -q --upgrade pip
    if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
      echo "[setup] GPU detected; installing PyTorch CUDA for Applio..."
      "$APPLIO_VENV/bin/pip" install -q --index-url https://download.pytorch.org/whl/cu126 torch torchaudio \
        || "$APPLIO_VENV/bin/pip" install -q --index-url https://download.pytorch.org/whl/cu124 torch torchaudio \
        || "$APPLIO_VENV/bin/pip" install -q torch torchaudio
    else
      echo "[setup] No GPU detected; installing PyTorch CPU for Applio..."
      "$APPLIO_VENV/bin/pip" install -q --index-url https://download.pytorch.org/whl/cpu torch torchaudio \
        || "$APPLIO_VENV/bin/pip" install -q torch torchaudio
    fi
    grep -vE '^(torch|torchaudio)([=<>!~].*)?$' "$APPLIO_DIR/requirements-engine.txt" > /tmp/applio-req-notorch.txt
    "$APPLIO_VENV/bin/pip" install -q -r /tmp/applio-req-notorch.txt python-multipart fastapi uvicorn
    rm -f /tmp/applio-req-notorch.txt
  fi

  cp "$REPO_DIR/docker/applio/server.py" /content/applio_server.py

  download_asset() {
    local url="$1"
    local dest="$2"
    if [ -s "$dest" ]; then
      return 0
    fi
    echo "[setup] Downloading RVC asset $(basename "$dest") -> Google Drive..."
    mkdir -p "$(dirname "$dest")"
    curl -fsSL --retry 3 -o "$dest.tmp" "$url"
    mv "$dest.tmp" "$dest"
  }

  APPLIO_HF="https://huggingface.co/IAHispano/Applio/resolve/main/Resources"
  download_asset "$APPLIO_HF/embedders/contentvec/pytorch_model.bin" "$DRIVE_ROOT/applio_assets/embedders/contentvec/pytorch_model.bin"
  download_asset "$APPLIO_HF/embedders/contentvec/config.json" "$DRIVE_ROOT/applio_assets/embedders/contentvec/config.json"
  download_asset "$APPLIO_HF/predictors/rmvpe.pt" "$DRIVE_ROOT/applio_assets/predictors/rmvpe.pt"
  download_asset "$APPLIO_HF/predictors/fcpe.pt" "$DRIVE_ROOT/applio_assets/predictors/fcpe.pt"
  download_asset "$APPLIO_HF/predictors/swift.onnx" "$DRIVE_ROOT/applio_assets/predictors/swift.onnx"
fi

# 9. Seed default voice-dubbing.json on Drive on first run (never overwrite user settings)
if [ ! -f "$DRIVE_ROOT/data/voice-dubbing.json" ]; then
  cat > "$DRIVE_ROOT/data/voice-dubbing.json" <<'JSON'
{
  "enabled": true,
  "target_language": "vi",
  "edge_voice": "vi-VN-HoaiMyNeural",
  "edge_rate": "+0%",
  "edge_pitch": "+0Hz",
  "edge_volume": "+0%",
  "original_audio_mode": "duck",
  "original_audio_gain_db": -18.0,
  "dubbing_gain_db": 0.0,
  "max_speedup": 1.3,
  "rvc": {
    "enabled": true,
    "applio_url": "http://127.0.0.1:6969",
    "model_name": "",
    "index_name": "",
    "pitch": 0,
    "f0_method": "rmvpe",
    "index_rate": 0.75,
    "rms_mix_rate": 0.25,
    "protect": 0.33,
    "filter_radius": 3,
    "timeout_sec": 120
  }
}
JSON
fi

# 10. Install cloudflared binary for zero-config HTTPS tunnel
if ! command -v cloudflared >/dev/null 2>&1; then
  echo "[setup] Installing cloudflared..."
  curl -fsSL -o /usr/local/bin/cloudflared \
    https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
  chmod +x /usr/local/bin/cloudflared
fi

echo "[setup] Complete! All models, RVC assets, settings, and project data will persist under $DRIVE_ROOT"