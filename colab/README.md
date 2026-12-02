# Running AutoClip on Google Colab

This folder packages AutoClip to run on **Google Colab (T4 GPU)** while persisting **all models, settings, projects, exports, and databases** across sessions on **Google Drive**.

## Persistent Google Drive Layout

Everything worth keeping is stored under `DRIVE_DIR` (default: `/content/drive/MyDrive/AutoClip_Data`):

```text
MyDrive/AutoClip_Data/
├── applio_assets/               # Cached Applio RVC v2 base models (~603 MB: rmvpe.pt, fcpe.pt, contentvec)
├── build_cache/                 # Cached compiled frontend/dist tarballs keyed by git commit SHA
├── cache/
│   ├── huggingface/             # HF_HOME (HuggingFace & Vision/Whisper model downloads)
│   └── torch/                   # TORCH_HOME checkpoints
├── data/                        # Symlinked to /content/autoclip/data and set as AUTOCLIP_DATA_DIR
│   ├── autoclip.db              # Atomically synced from /content/runtime/autoclip.db every 20s + on shutdown
│   ├── ai-model-settings.json   # API keys, endpoints, model selections
│   ├── voice-dubbing.json       # Global Edge-TTS + Applio RVC v2 defaults
│   ├── settings.json            # App settings
│   ├── rvc_models/              # Uploaded .pth & .index RVC voice models
│   ├── whisper-models/          # Downloaded faster-whisper models
│   ├── sensevoice/              # Downloaded SenseVoice runtime/models
│   ├── projects/                # Raw videos, SRTs, drafts, subtitles_cache, rendered exports
│   └── uploads/
└── ollama/                      # OLLAMA_MODELS directory (models pulled via Settings → AI Providers → Ollama persist here)
```

> **Why SQLite runs on `/content/runtime/autoclip.db` and syncs to Drive:**
> Google Drive FUSE does not support fast concurrent SQLite WAL locking between Uvicorn and Celery. Running live writes on Colab's local SSD and atomically backing up every 20 seconds via `colab/sqlite_drive_sync.py` prevents database lock errors while preserving durability across sessions.

---

## Step 1: Push Your Repository to GitHub

1. Create a repository/fork on GitHub (for example `https://github.com/YOUR_USERNAME/autoclip.git`).
2. Add your remote and push your branch (never commit `.env`, API keys, or `data/`):
   ```bash
   git remote add myfork https://github.com/YOUR_USERNAME/autoclip.git
   git push -u myfork main
   ```

> **Pre-built frontend tip (optional):** Because `frontend/dist` is gitignored, the very first Colab run for a commit installs Node 20, builds `frontend/dist`, and caches `frontend-<sha>.tar.gz` to your Google Drive `build_cache/`. Every subsequent Colab session restores it in ~2 seconds!

---

## Step 2: Launch on Google Colab

1. Open [Google Colab](https://colab.research.google.com/) → **File → Open notebook → GitHub** → enter `https://github.com/YOUR_USERNAME/autoclip` and select `colab/AutoClip_Colab.ipynb`.
2. Switch runtime to GPU: **Runtime → Change runtime type → T4 GPU**.
3. Run **Cell 1** (mounts Google Drive; set `GITHUB_REPO_URL` to your repository URL).
4. Run **Cell 2** (pulls latest code from GitHub).
5. Run **Cell 3** (installs `ffmpeg`, `redis-server`, Python deps, Ollama, CUDA Applio RVC v2, `cloudflared`, and restores/caches Drive assets).
6. Run **Cell 4** and wait ~20 seconds for the public `https://*.trycloudflare.com` URL (or switch `TUNNEL_METHOD` to `colab` or `ngrok`).
7. Before closing Colab manually, you may run **Cell 5** (or stop Cell 4 cleanly via the Stop button) to force an immediate final SQLite sync to Google Drive.

---

## Optional: Migrate Existing Local Docker Settings & Models to Google Drive

If you already configured models/settings locally in `./data/`, copy them into `MyDrive/AutoClip_Data/`:

- Copy `./data/ai-model-settings.json`, `./data/voice-dubbing.json`, `./data/autoclip.db`, `./data/rvc_models/`, and `./data/projects/` → `MyDrive/AutoClip_Data/data/`
- Copy `./data/applio_assets/` → `MyDrive/AutoClip_Data/applio_assets/`
- Copy `./data/ollama/` → `MyDrive/AutoClip_Data/ollama/`

Compatibility aliases (`127.0.0.1 applio ollama redis`) are automatically added to `/etc/hosts` by `setup_colab.sh`, so existing `http://applio:6969` or `http://ollama:11434/v1` URLs inside `voice-dubbing.json` and `ai-model-settings.json` continue to work without manual editing.
