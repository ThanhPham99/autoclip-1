# Applio RVC v2 Sidecar for AutoClip

This optional sidecar exposes Applio's RVC v2 voice conversion over HTTP (`:6969`) so AutoClip can convert Edge-TTS speech into any custom `.pth` / `.index` RVC v2 voice model.

## Quick Start

1. Place your RVC v2 model files inside `./data/rvc_models/<voice_name>/` (or upload them from **Settings > Voice Dubbing**):
   ```text
   data/rvc_models/
     my_vietnamese_voice/
       my_voice.pth
       added_IVF256_Flat_nprobe_1_my_voice_v2.index   # optional
   ```

2. Start AutoClip with the `rvc` profile:
   ```bash
   docker compose --profile rvc up -d --build
   ```

3. For NVIDIA CUDA GPUs (optional), build with CUDA PyTorch wheels:
   ```bash
   docker compose --profile rvc build --build-arg TORCH_INDEX_URL=https://download.pytorch.org/whl/cu121 applio
   ```
   On low-VRAM GPUs (e.g. 2 GB GT 1030) or CPU-only hosts, AutoClip automatically chunks long dubbing tracks into 40-second segments.

4. Or point `APPLIO_API_URL` (or Settings UI) to an existing standalone Applio Gradio WebUI instance (`http://host.docker.internal:6969`).
