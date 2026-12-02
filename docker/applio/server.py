"""Lightweight FastAPI wrapper around Applio RVC v2 inference."""
from __future__ import annotations

import inspect
import logging
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import Response

logger = logging.getLogger(__name__)

APPLIO_DIR = Path(os.getenv('APPLIO_DIR', '/app/Applio')).resolve()
MODELS_DIR = Path(os.getenv('RVC_MODELS_DIR', '/app/rvc_models')).resolve()

if APPLIO_DIR.is_dir() and str(APPLIO_DIR) not in sys.path:
    sys.path.insert(0, str(APPLIO_DIR))

app = FastAPI(title='AutoClip Applio RVC v2 Sidecar', version='1.0.0')


def _scan_models() -> list[dict[str, Any]]:
    if not MODELS_DIR.is_dir():
        return []
    models: list[dict[str, Any]] = []
    for pth in sorted(MODELS_DIR.rglob('*.pth')):
        try:
            rel = pth.relative_to(MODELS_DIR)
        except ValueError:
            continue
        if len(rel.parts) > 3 or not pth.is_file():
            continue
        same_dir_indexes = sorted(pth.parent.glob('*.index'))
        matched_index = ''
        if same_dir_indexes:
            stem_lower = pth.stem.lower()
            exact = [idx for idx in same_dir_indexes if stem_lower in idx.stem.lower()]
            chosen = exact[0] if exact else same_dir_indexes[0]
            matched_index = chosen.relative_to(MODELS_DIR).as_posix()
        models.append({
            'name': pth.stem,
            'model_path': rel.as_posix(),
            'index_path': matched_index,
            'size_mb': round(pth.stat().st_size / (1024 * 1024), 1),
        })
    return models


def _resolve_under_models(rel_or_name: str, *, suffix: str) -> Path | None:
    cleaned = (rel_or_name or '').strip().replace('\\', '/')
    if not cleaned:
        return None
    candidate = (MODELS_DIR / cleaned).resolve()
    if MODELS_DIR in candidate.parents and candidate.is_file():
        return candidate
    for item in MODELS_DIR.rglob(f'*{suffix}'):
        if item.name == cleaned or item.stem == cleaned:
            return item.resolve()
    return None


def _device_name() -> str:
    try:
        import torch  # type: ignore[import-not-found]
        return 'cuda' if torch.cuda.is_available() else 'cpu'
    except Exception:  # noqa: BLE001
        return 'cpu'


def _applio_runner():
    try:
        import core  # type: ignore[import-not-found]
        fn = getattr(core, 'run_infer_script', None)
        if callable(fn):
            return fn
    except Exception:  # noqa: BLE001
        pass
    return None


def _prerequisites_ready() -> bool:
    rmvpe = APPLIO_DIR / 'rvc' / 'models' / 'predictors' / 'rmvpe.pt'
    contentvec = APPLIO_DIR / 'rvc' / 'models' / 'embedders' / 'contentvec' / 'pytorch_model.bin'
    return rmvpe.is_file() and rmvpe.stat().st_size > 0 and contentvec.is_file() and contentvec.stat().st_size > 0


@app.get('/health')
def health():
    runner = _applio_runner()
    return {
        'ok': True,
        'engine': 'applio-sidecar',
        'device': _device_name(),
        'applio_ready': runner is not None,
        'prerequisites_ready': _prerequisites_ready(),
        'models_count': len(_scan_models()),
    }


@app.post('/api/prerequisites')
def download_prerequisites():
    try:
        os.chdir(APPLIO_DIR)
        import core  # type: ignore[import-not-found]
        fn = getattr(core, 'run_prerequisites_script', None)
        if not callable(fn):
            raise RuntimeError('run_prerequisites_script not found')
        msg = fn(pretraineds_hifigan=False, models=True, exe=False)
        return {'ok': True, 'prerequisites_ready': _prerequisites_ready(), 'message': str(msg)}
    except Exception as exc:  # noqa: BLE001
        logger.exception('Failed to download Applio prerequisites')
        raise HTTPException(500, f'Prerequisites download failed: {exc}') from None


@app.get('/api/models')
def list_models():
    return {'models': _scan_models(), 'models_dir': str(MODELS_DIR)}


@app.post('/api/infer')
async def infer(
    audio: UploadFile = File(...),
    model_name: str = Form(...),
    index_name: str = Form(default=''),
    pitch: int = Form(default=0),
    f0_method: str = Form(default='rmvpe'),
    index_rate: float = Form(default=0.75),
    rms_mix_rate: float = Form(default=0.25),
    protect: float = Form(default=0.33),
    filter_radius: int = Form(default=3),
):
    runner = _applio_runner()
    if runner is None:
        raise HTTPException(503, 'Applio core inference module is not available in this container')

    pth_path = _resolve_under_models(model_name, suffix='.pth')
    if pth_path is None:
        raise HTTPException(404, f'RVC model not found: {model_name}')

    idx_path = _resolve_under_models(index_name, suffix='.index') if index_name.strip() else None
    if idx_path is None:
        same_dir_indexes = sorted(pth_path.parent.glob('*.index'))
        if same_dir_indexes:
            idx_path = same_dir_indexes[0]

    payload = await audio.read()
    if not payload:
        raise HTTPException(400, 'Empty input audio')

    with tempfile.TemporaryDirectory(prefix='applio-infer-') as temp:
        temp_dir = Path(temp)
        in_wav = temp_dir / 'input.wav'
        out_wav = temp_dir / 'output.wav'
        in_wav.write_bytes(payload)

        sig = inspect.signature(runner)
        candidate_kwargs: dict[str, Any] = {
            'pitch': int(pitch),
            'f0_up_key': int(pitch),
            'filter_radius': int(filter_radius),
            'index_rate': float(index_rate),
            'rms_mix_rate': float(rms_mix_rate),
            'volume_envelope': float(rms_mix_rate),
            'protect': float(protect),
            'hop_length': 128,
            'f0_method': f0_method,
            'input_path': str(in_wav),
            'output_path': str(out_wav),
            'pth_path': str(pth_path),
            'index_path': str(idx_path) if idx_path else '',
            'split_audio': False,
            'f0_autotune': False,
            'f0_autotune_strength': 1.0,
            'proposed_pitch': False,
            'proposed_pitch_threshold': 155.0,
            'formant_shifting': False,
            'formant_qfrency': 1.0,
            'formant_timbre': 1.0,
            'clean_audio': False,
            'clean_strength': 0.5,
            'export_format': 'WAV',
            'embedder_model': 'contentvec',
            'embedder_model_custom': '',
            'upscale_audio': False,
            'sid': 0,
        }
        filtered_kwargs = {k: v for k, v in candidate_kwargs.items() if k in sig.parameters}
        try:
            os.chdir(APPLIO_DIR)
            runner(**filtered_kwargs)
        except Exception as exc:  # noqa: BLE001
            logger.exception('Applio inference failed')
            raise HTTPException(500, f'Applio inference failed: {exc}') from None

        if not out_wav.is_file() or out_wav.stat().st_size == 0:
            produced = sorted(temp_dir.glob('output.*'))
            if not produced:
                raise HTTPException(500, 'Applio produced no output file')
            out_wav = produced[0]
        return Response(content=out_wav.read_bytes(), media_type='audio/wav')
