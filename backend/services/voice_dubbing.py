"""Voice dubbing engine: translation + Edge-TTS synthesis + Applio RVC v2 voice conversion."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import math
from pathlib import Path
import re
import subprocess
import tempfile
import time
from typing import Any
from urllib.parse import quote

import requests

from backend.core.failure_codes import UserFacingError
from backend.core import project_cancellation
from backend.services import voice_dubbing_settings
from backend.services.studio.models import Draft, DraftVoiceDubbing
from backend.utils.ffmpeg_utils import get_ffmpeg_path, get_ffprobe_path

logger = logging.getLogger(__name__)

DUBBING_LANGUAGES: list[dict[str, str]] = [
    {'code': 'vi', 'label': 'Tiếng Việt', 'english_name': 'Vietnamese'},
    {'code': 'en', 'label': 'English', 'english_name': 'English'},
    {'code': 'zh', 'label': '简体中文', 'english_name': 'Simplified Chinese'},
    {'code': 'ja', 'label': '日本語', 'english_name': 'Japanese'},
    {'code': 'ko', 'label': '한국어', 'english_name': 'Korean'},
    {'code': 'es', 'label': 'Español', 'english_name': 'Spanish'},
    {'code': 'fr', 'label': 'Français', 'english_name': 'French'},
    {'code': 'de', 'label': 'Deutsch', 'english_name': 'German'},
    {'code': 'th', 'label': 'ไทย', 'english_name': 'Thai'},
]

LANGUAGE_DISPLAY_NAMES: dict[str, str] = {
    'vi': 'Vietnamese (Tiếng Việt)',
    'en': 'English',
    'zh': 'Simplified Chinese (简体中文)',
    'ja': 'Japanese (日本語)',
    'ko': 'Korean (한국어)',
    'es': 'Spanish (Español)',
    'fr': 'French (Français)',
    'de': 'German (Deutsch)',
    'th': 'Thai (ภาษาไทย)',
}

CURATED_EDGE_VOICES: list[dict[str, str]] = [
    {'id': 'vi-VN-HoaiMyNeural', 'name': 'Hoài My (Nữ · Miền Nam/Chuẩn)', 'language': 'vi', 'locale': 'vi-VN', 'gender': 'Female'},
    {'id': 'vi-VN-NamMinhNeural', 'name': 'Nam Minh (Nam · Chuẩn)', 'language': 'vi', 'locale': 'vi-VN', 'gender': 'Male'},
    {'id': 'en-US-AndrewMultilingualNeural', 'name': 'Andrew Multilingual (Male)', 'language': 'en', 'locale': 'en-US', 'gender': 'Male'},
    {'id': 'en-US-EmmaMultilingualNeural', 'name': 'Emma Multilingual (Female)', 'language': 'en', 'locale': 'en-US', 'gender': 'Female'},
    {'id': 'en-US-AriaNeural', 'name': 'Aria (Female · US)', 'language': 'en', 'locale': 'en-US', 'gender': 'Female'},
    {'id': 'en-US-GuyNeural', 'name': 'Guy (Male · US)', 'language': 'en', 'locale': 'en-US', 'gender': 'Male'},
    {'id': 'zh-CN-XiaoxiaoNeural', 'name': '晓晓 (女 · 普通话)', 'language': 'zh', 'locale': 'zh-CN', 'gender': 'Female'},
    {'id': 'zh-CN-YunxiNeural', 'name': '云希 (男 · 普通话)', 'language': 'zh', 'locale': 'zh-CN', 'gender': 'Male'},
    {'id': 'zh-CN-YunjianNeural', 'name': '云健 (男 · 播音)', 'language': 'zh', 'locale': 'zh-CN', 'gender': 'Male'},
    {'id': 'ja-JP-NanamiNeural', 'name': 'Nanami (Female)', 'language': 'ja', 'locale': 'ja-JP', 'gender': 'Female'},
    {'id': 'ja-JP-KeitaNeural', 'name': 'Keita (Male)', 'language': 'ja-JP', 'gender': 'Male'},
    {'id': 'ko-KR-SunHiNeural', 'name': 'SunHi (Female)', 'language': 'ko', 'locale': 'ko-KR', 'gender': 'Female'},
    {'id': 'ko-KR-InJoonNeural', 'name': 'InJoon (Male)', 'language': 'ko', 'locale': 'ko-KR', 'gender': 'Male'},
    {'id': 'es-ES-ElviraNeural', 'name': 'Elvira (Female · ES)', 'language': 'es', 'locale': 'es-ES', 'gender': 'Female'},
    {'id': 'es-MX-DaliaNeural', 'name': 'Dalia (Female · MX)', 'language': 'es', 'locale': 'es-MX', 'gender': 'Female'},
    {'id': 'es-ES-AlvaroNeural', 'name': 'Alvaro (Male · ES)', 'language': 'es', 'locale': 'es-ES', 'gender': 'Male'},
    {'id': 'fr-FR-DeniseNeural', 'name': 'Denise (Female)', 'language': 'fr', 'locale': 'fr-FR', 'gender': 'Female'},
    {'id': 'fr-FR-HenriNeural', 'name': 'Henri (Male)', 'language': 'fr', 'locale': 'fr-FR', 'gender': 'Male'},
    {'id': 'de-DE-KatjaNeural', 'name': 'Katja (Female)', 'language': 'de', 'locale': 'de-DE', 'gender': 'Female'},
    {'id': 'de-DE-ConradNeural', 'name': 'Conrad (Male)', 'language': 'de', 'locale': 'de-DE', 'gender': 'Male'},
    {'id': 'th-TH-PremwadeeNeural', 'name': 'Premwadee (Female)', 'language': 'th', 'locale': 'th-TH', 'gender': 'Female'},
    {'id': 'th-TH-NiwatNeural', 'name': 'Niwat (Male)', 'language': 'th', 'locale': 'th-TH', 'gender': 'Male'},
]

SAMPLE_TEXT_BY_LANGUAGE: dict[str, str] = {
    'vi': 'Xin chào, đây là bản nghe thử giọng lồng tiếng tự động bằng Edge TTS và RVC trên AutoClip.',
    'en': 'Hello, this is a voice dubbing preview generated with Edge TTS and RVC on AutoClip.',
    'zh': '你好，这是 AutoClip 使用 Edge TTS 与 RVC 合成的自动配音试听效果。',
    'ja': 'こんにちは、これは AutoClip の Edge TTS と RVC による自動吹き替えのテスト音声です。',
    'ko': '안녕하세요, AutoClip의 Edge TTS와 RVC 자동 더빙 미리듣기입니다.',
    'es': 'Hola, esta es una prueba de doblaje automático con Edge TTS y RVC en AutoClip.',
    'fr': 'Bonjour, ceci est un aperçu du doublage automatique avec Edge TTS et RVC dans AutoClip.',
    'de': 'Hallo, dies ist eine Vorschau der automatischen Synchronisation mit Edge TTS und RVC in AutoClip.',
    'th': 'สวัสดี นี่คือตัวอย่างเสียงพากย์อัตโนมัติด้วย Edge TTS และ RVC บน AutoClip',
}

_DUBBING_TRANSLATION_PROMPT = (
    'You are an expert video dubbing script translator. Translate the numbered subtitle cues into natural, '
    'spoken {target_lang} suitable for voiceover dubbing. Keep each cue concise so its spoken duration closely '
    'matches the original timing. Preserve proper nouns and technical terms. Do not merge, split, add, or drop '
    'any cue numbers. Return ONLY valid JSON: {{"cues":[{{"n":1,"text":"..."}}]}}.'
)

_SAFE_MODEL_SEGMENT = re.compile(r'^[a-zA-Z0-9._ -]+$')
_SAFE_WAV_NAME = re.compile(r'^[a-zA-Z0-9_.-]+\.wav$')
_RVC_CHUNK_SECONDS = 40.0
_MAX_UPLOAD_BYTES = 512 * 1024 * 1024  # 512 MiB cap for .pth / .index uploads
_EDGE_TTS_MAX_ATTEMPTS = 3
_EDGE_TTS_RETRY_DELAYS = (0.35, 0.8)


def _require_edge_tts():
    try:
        import edge_tts  # type: ignore[import-not-found]
        return edge_tts
    except ImportError as exc:
        raise UserFacingError('edge-tts is not installed; run pip install edge-tts') from exc


def _run_coro(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def default_voice_for_language(language: str | None) -> str:
    lang = (language or 'vi').split('-', 1)[0].lower()
    for voice in CURATED_EDGE_VOICES:
        if voice['language'] == lang:
            return voice['id']
    return 'vi-VN-HoaiMyNeural'


def sample_text_for_language(language: str | None) -> str:
    lang = (language or 'vi').split('-', 1)[0].lower()
    return SAMPLE_TEXT_BY_LANGUAGE.get(lang, SAMPLE_TEXT_BY_LANGUAGE['vi'])


def list_edge_voices(language: str | None = None, *, live: bool = False) -> list[dict[str, str]]:
    """Return curated voices (and optionally live Edge-TTS voices filtered by language)."""
    lang = (language or '').split('-', 1)[0].lower() if language else ''
    curated = [v for v in CURATED_EDGE_VOICES if not lang or v['language'] == lang]
    if not live:
        return curated
    try:
        edge_tts = _require_edge_tts()
        raw_voices = _run_coro(edge_tts.list_voices())
    except Exception as exc:  # noqa: BLE001 - network/package fallback to curated catalog
        logger.debug('Falling back to curated Edge voices: %s', type(exc).__name__)
        return curated
    seen = {v['id'] for v in curated}
    merged = list(curated)
    for item in raw_voices or []:
        short_name = str(item.get('ShortName') or '').strip()
        locale = str(item.get('Locale') or '').strip()
        item_lang = locale.split('-', 1)[0].lower()
        if not short_name or short_name in seen:
            continue
        if lang and item_lang != lang:
            continue
        seen.add(short_name)
        gender = str(item.get('Gender') or '').strip()
        friendly = str(item.get('FriendlyName') or short_name).strip()
        merged.append({
            'id': short_name,
            'name': f'{short_name} ({gender})' if gender else friendly,
            'language': item_lang or lang or 'other',
            'locale': locale,
            'gender': gender,
        })
    return merged


def probe_audio_duration(path: Path) -> float:
    """Return audio duration in seconds using ffprobe."""
    proc = subprocess.run(
        [
            get_ffprobe_path(), '-v', 'error',
            '-show_entries', 'format=duration',
            '-of', 'default=noprint_wrappers=1:nokey=1',
            str(path),
        ],
        capture_output=True, text=True, check=True, timeout=30,
    )
    val = float((proc.stdout or '0').strip() or 0.0)
    return max(0.0, val) if math.isfinite(val) else 0.0


def _convert_to_pcm_wav(src: Path, dst: Path, *, trim_silence: bool = False) -> Path:
    af_parts = ['aresample=48000:async=1:first_pts=0', 'aformat=sample_fmts=s16:channel_layouts=stereo']
    if trim_silence:
        af_parts.append('silenceremove=start_periods=1:start_threshold=-50dB:start_silence=0.04')
    cmd = [
        get_ffmpeg_path(), '-v', 'error', '-y', '-i', str(src),
        '-af', ','.join(af_parts),
        '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2',
        str(dst),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=120)
    return dst


async def _edge_save_mp3(text: str, voice: str, rate: str, pitch: str, volume: str, mp3_path: Path) -> None:
    edge_tts = _require_edge_tts()
    communicate = edge_tts.Communicate(text=text, voice=voice, rate=rate, pitch=pitch, volume=volume)
    await communicate.save(str(mp3_path))


def synthesize_edge_tts(
    text: str,
    output_wav: Path,
    *,
    voice: str = 'vi-VN-HoaiMyNeural',
    rate: str = '+0%',
    pitch: str = '+0Hz',
    volume: str = '+0%',
    trim_silence: bool = True,
) -> Path:
    """Synthesize speech with Edge-TTS and convert to 48 kHz stereo PCM WAV."""
    cleaned = ' '.join(str(text or '').split()).strip()
    if not cleaned:
        raise ValueError('Cannot synthesize empty text')
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='ac-edgetts-') as temp:
        mp3_path = Path(temp) / 'speech.mp3'
        last_exc: Exception | None = None
        for attempt in range(1, _EDGE_TTS_MAX_ATTEMPTS + 1):
            try:
                if mp3_path.exists():
                    mp3_path.unlink()
                _run_coro(_edge_save_mp3(cleaned, voice, rate, pitch, volume, mp3_path))
                if not mp3_path.is_file() or mp3_path.stat().st_size == 0:
                    raise RuntimeError('Edge-TTS produced an empty audio stream')
                last_exc = None
                break
            except (UserFacingError, ValueError):
                raise
            except Exception as exc:  # noqa: BLE001 - retry transient websocket/network drops
                last_exc = exc
                if attempt >= _EDGE_TTS_MAX_ATTEMPTS:
                    break
                delay = _EDGE_TTS_RETRY_DELAYS[min(attempt - 1, len(_EDGE_TTS_RETRY_DELAYS) - 1)]
                logger.warning(
                    'Edge-TTS attempt %d/%d failed (%s); retrying in %.2fs',
                    attempt, _EDGE_TTS_MAX_ATTEMPTS, type(exc).__name__, delay,
                )
                time.sleep(delay)
        if last_exc is not None:
            raise last_exc
        _convert_to_pcm_wav(mp3_path, output_wav, trim_silence=trim_silence)
    if not output_wav.is_file() or output_wav.stat().st_size == 0:
        raise RuntimeError('Failed to convert Edge-TTS output to WAV')
    return output_wav


def atempo_filter_chain(speed: float) -> str:
    """Build a valid FFmpeg atempo chain (each factor stays within [0.5, 2.0])."""
    if speed <= 1.001:
        return ''
    factors: list[float] = []
    remaining = speed
    while remaining > 2.0:
        factors.append(2.0)
        remaining /= 2.0
    if remaining > 1.001:
        factors.append(remaining)
    return ','.join(f'atempo={f:.4f}' for f in factors)


def align_cue_wav(
    raw_wav: Path,
    out_wav: Path,
    max_slot_sec: float,
    *,
    max_speedup: float = 1.30,
) -> float:
    """Fit a synthesized cue WAV into its timeline slot without excessive pitch/speed distortion."""
    duration = probe_audio_duration(raw_wav)
    if duration <= 0:
        return 0.0
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    slot = max(0.25, max_slot_sec)
    if duration <= slot:
        if raw_wav != out_wav:
            out_wav.write_bytes(raw_wav.read_bytes())
        return duration

    needed_speed = duration / slot
    applied_speed = min(max(1.0, max_speedup), needed_speed)
    filters = [atempo_filter_chain(applied_speed)] if applied_speed > 1.01 else []
    if duration / applied_speed > slot + 0.05:
        filters.append(f'atrim=duration={slot:.3f}')
        filters.append(f'afade=t=out:st={max(0.0, slot - 0.03):.3f}:d=0.03')
    filters.append('aresample=48000:async=1:first_pts=0')
    cmd = [
        get_ffmpeg_path(), '-v', 'error', '-y', '-i', str(raw_wav),
        '-af', ','.join(filters),
        '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2',
        str(out_wav),
    ]
    subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=60)
    return probe_audio_duration(out_wav)


def composite_dubbing_track(
    placed_cues: list[tuple[float, Path]],
    total_duration: float,
    output_wav: Path,
) -> Path:
    """Place cue WAV files onto a silent 48 kHz stereo timeline of `total_duration`."""
    output_wav.parent.mkdir(parents=True, exist_ok=True)
    duration = max(0.1, float(total_duration))
    # Initialize silent canvas
    subprocess.run(
        [
            get_ffmpeg_path(), '-v', 'error', '-y',
            '-f', 'lavfi', '-i', f'anullsrc=channel_layout=stereo:sample_rate=48000:d={duration:.6f}',
            '-t', f'{duration:.6f}',
            '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2',
            str(output_wav),
        ],
        capture_output=True, text=True, check=True, timeout=60,
    )
    if not placed_cues:
        return output_wav

    batch_size = 24
    with tempfile.TemporaryDirectory(prefix='ac-dub-comp-') as temp:
        temp_dir = Path(temp)
        current_canvas = output_wav
        for batch_idx in range(0, len(placed_cues), batch_size):
            batch = placed_cues[batch_idx:batch_idx + batch_size]
            next_canvas = temp_dir / f'canvas_{batch_idx}.wav'
            cmd = [get_ffmpeg_path(), '-v', 'error', '-y', '-i', str(current_canvas)]
            filter_parts: list[str] = ['[0:a]anull[c0]']
            mix_inputs = ['[c0]']
            for idx, (offset_sec, cue_path) in enumerate(batch, start=1):
                cmd += ['-i', str(cue_path)]
                delay_ms = max(0, int(round(offset_sec * 1000)))
                label = f'[d{idx}]'
                filter_parts.append(
                    f'[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,'
                    f'adelay={delay_ms}|{delay_ms}{label}'
                )
                mix_inputs.append(label)
            filter_parts.append(
                f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:"
                f"dropout_transition=0:normalize=0,atrim=duration={duration:.6f}[out]"
            )
            cmd += [
                '-filter_complex', ';'.join(filter_parts),
                '-map', '[out]',
                '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2',
                str(next_canvas),
            ]
            subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=180)
            current_canvas = next_canvas
        if current_canvas != output_wav:
            output_wav.write_bytes(current_canvas.read_bytes())
    return output_wav


# ---------------------------------------------------------------------------
# Applio / RVC v2 management & inference
# ---------------------------------------------------------------------------


def _scan_local_rvc_models() -> list[dict[str, Any]]:
    base = voice_dubbing_settings.rvc_models_dir()
    if not base.is_dir():
        return []
    base_resolved = base.resolve()
    pth_files: list[Path] = []
    for candidate in sorted(base_resolved.rglob('*.pth')):
        try:
            rel = candidate.relative_to(base_resolved)
        except ValueError:
            continue
        if len(rel.parts) <= 3 and candidate.is_file():
            pth_files.append(candidate)

    models: list[dict[str, Any]] = []
    for pth in pth_files:
        rel_pth = pth.relative_to(base_resolved).as_posix()
        # Look for matching .index in same folder first, then anywhere with same stem.
        same_dir_indexes = sorted(pth.parent.glob('*.index'))
        matched_index = ''
        if same_dir_indexes:
            stem_lower = pth.stem.lower()
            exact = [idx for idx in same_dir_indexes if stem_lower in idx.stem.lower()]
            chosen = exact[0] if exact else same_dir_indexes[0]
            matched_index = chosen.relative_to(base_resolved).as_posix()
        models.append({
            'name': pth.stem,
            'model_path': rel_pth,
            'index_path': matched_index,
            'size_mb': round(pth.stat().st_size / (1024 * 1024), 1),
            'source': 'local',
        })
    return models


def list_rvc_models(applio_url: str | None = None) -> list[dict[str, Any]]:
    """List local `.pth` models under `rvc_models/` merged with optional Applio remote list."""
    models = _scan_local_rvc_models()
    seen = {m['model_path'] for m in models}
    url = (applio_url or '').strip().rstrip('/')
    if url:
        try:
            resp = requests.get(f'{url}/api/models', timeout=3.0)
            if resp.ok:
                payload = resp.json()
                for item in payload.get('models', []) if isinstance(payload, dict) else []:
                    if not isinstance(item, dict):
                        continue
                    rel = str(item.get('model_path') or '').strip()
                    if rel and rel not in seen:
                        seen.add(rel)
                        models.append({
                            'name': str(item.get('name') or Path(rel).stem),
                            'model_path': rel,
                            'index_path': str(item.get('index_path') or ''),
                            'size_mb': float(item.get('size_mb') or 0.0),
                            'source': 'applio',
                        })
        except Exception as exc:  # noqa: BLE001 - local scan remains available when Applio is offline
            logger.debug('Could not query Applio models at %s: %s', url, type(exc).__name__)
    return models


def _sanitize_filename(name: str, allowed_exts: tuple[str, ...]) -> str:
    raw = Path(name or '').name.strip()
    if not raw or raw in ('.', '..') or '/' in name or '\\' in name:
        raise ValueError('Invalid filename')
    if not _SAFE_MODEL_SEGMENT.match(raw):
        raise ValueError('Filename contains unsupported characters')
    ext = Path(raw).suffix.lower()
    if ext not in allowed_exts:
        raise ValueError(f'Unsupported file extension: {ext or "(none)"}')
    return raw


def save_uploaded_rvc_model(
    model_filename: str,
    model_bytes: bytes,
    *,
    index_filename: str | None = None,
    index_bytes: bytes | None = None,
    folder_name: str | None = None,
) -> dict[str, Any]:
    """Validate and save an uploaded RVC `.pth` model (and optional `.index`) into `rvc_models/`."""
    if not model_bytes:
        raise ValueError('Model file is empty')
    if len(model_bytes) > _MAX_UPLOAD_BYTES:
        raise ValueError('Model file exceeds 512 MB limit')

    safe_model_name = _sanitize_filename(model_filename, ('.pth',))
    stem = Path(safe_model_name).stem
    raw_folder = (folder_name or stem).strip()
    if not raw_folder or raw_folder in ('.', '..') or not _SAFE_MODEL_SEGMENT.match(raw_folder):
        raise ValueError('Invalid model folder name')

    base = voice_dubbing_settings.rvc_models_dir().resolve()
    target_dir = (base / raw_folder).resolve()
    if base not in target_dir.parents:
        raise ValueError('Invalid target directory')
    target_dir.mkdir(parents=True, exist_ok=True)

    model_dest = target_dir / safe_model_name
    model_dest.write_bytes(model_bytes)

    index_rel = ''
    if index_filename and index_bytes:
        if len(index_bytes) > _MAX_UPLOAD_BYTES:
            raise ValueError('Index file exceeds 512 MB limit')
        safe_index_name = _sanitize_filename(index_filename, ('.index',))
        index_dest = target_dir / safe_index_name
        index_dest.write_bytes(index_bytes)
        index_rel = index_dest.relative_to(base).as_posix()

    return {
        'name': stem,
        'model_path': model_dest.relative_to(base).as_posix(),
        'index_path': index_rel,
        'size_mb': round(len(model_bytes) / (1024 * 1024), 1),
    }


def delete_local_rvc_model(model_path: str) -> dict[str, Any]:
    """Delete an uploaded local `.pth` RVC model (and companion `.index`) safely."""
    raw = str(model_path or '').strip().lstrip('/')
    if not raw or not raw.lower().endswith('.pth'):
        raise ValueError('Invalid RVC model path')
    if '..' in Path(raw).parts or '\\' in raw:
        raise ValueError('Invalid RVC model path')

    base = voice_dubbing_settings.rvc_models_dir().resolve()
    target = (base / raw).resolve()
    if base not in target.parents:
        raise ValueError('Invalid RVC model path')
    if not target.is_file():
        raise FileNotFoundError(f'RVC model not found: {raw}')

    rel_path = target.relative_to(base).as_posix()
    stem = target.stem
    parent = target.parent
    target.unlink()

    if parent != base and parent.is_dir():
        remaining_pth = list(parent.glob('*.pth'))
        stem_lower = stem.lower()
        for idx_file in list(parent.glob('*.index')):
            if stem_lower in idx_file.stem.lower() or not remaining_pth:
                idx_file.unlink(missing_ok=True)
        try:
            if not any(parent.iterdir()):
                parent.rmdir()
        except OSError:
            pass

    cfg = voice_dubbing_settings.load_settings()
    if cfg.rvc.model_name == rel_path:
        cfg.rvc.model_name = ''
        cfg.rvc.index_name = ''
        voice_dubbing_settings.save_settings(cfg)

    return {
        'deleted': True,
        'model_path': rel_path,
        'name': stem,
    }


def check_applio_health(applio_url: str, *, timeout: float = 5.0) -> dict[str, Any]:
    """Probe an Applio sidecar (`/health`) or standalone Applio Gradio server (`/gradio_api/info`)."""
    url = (applio_url or '').strip().rstrip('/')
    if not url or not url.startswith(('http://', 'https://')):
        return {'ok': False, 'url': url, 'engine': 'unknown', 'device': '', 'models_count': 0, 'error': 'Invalid Applio URL'}

    try:
        resp = requests.get(f'{url}/health', timeout=timeout)
        if resp.ok:
            data = resp.json() if resp.headers.get('content-type', '').startswith('application/json') else {}
            return {
                'ok': True,
                'url': url,
                'engine': str(data.get('engine') or 'applio-sidecar'),
                'device': str(data.get('device') or ''),
                'models_count': int(data.get('models_count') or 0),
                'applio_ready': bool(data.get('applio_ready', True)),
                'error': '',
            }
    except requests.RequestException as exc:
        last_err = str(exc)
    else:
        last_err = f'HTTP {resp.status_code}'

    # Fallback probe for standalone Applio Gradio WebUI
    for suffix in ('/gradio_api/info', '/config'):
        try:
            resp = requests.get(f'{url}{suffix}', timeout=timeout)
            if resp.ok:
                return {
                    'ok': True,
                    'url': url,
                    'engine': 'applio-gradio',
                    'device': '',
                    'models_count': len(_scan_local_rvc_models()),
                    'applio_ready': True,
                    'error': '',
                }
        except requests.RequestException as exc:
            last_err = str(exc)

    return {'ok': False, 'url': url, 'engine': 'unknown', 'device': '', 'models_count': 0, 'error': last_err}


def _convert_chunk_gradio(
    chunk_wav: Path,
    out_wav: Path,
    *,
    applio_url: str,
    model_name: str,
    index_name: str,
    pitch: int,
    f0_method: str,
    index_rate: float,
    rms_mix_rate: float,
    protect: float,
    filter_radius: int,
    timeout_sec: int,
) -> Path:
    with chunk_wav.open('rb') as handle:
        up = requests.post(
            f'{applio_url}/gradio_api/upload',
            files={'files': (chunk_wav.name, handle, 'audio/wav')},
            timeout=min(30, timeout_sec),
        )
    up.raise_for_status()
    uploaded = up.json()
    remote_path = uploaded[0] if isinstance(uploaded, list) and uploaded else ''
    if not remote_path:
        raise RuntimeError('Applio Gradio upload returned no file path')

    call_payload = {
        'data': [
            pitch,
            filter_radius,
            index_rate,
            rms_mix_rate,
            protect,
            0.0,       # hop_length / clean strength
            f0_method,
            {'path': remote_path, 'meta': {'_type': 'gradio.FileData'}},
            '',
            model_name,
            index_name,
            False,     # split_audio
            False,     # f0_autotune
            1.0,       # f0_autotune_strength
            False,     # clean_audio
            0.5,       # clean_strength
            'WAV',     # export_format
        ]
    }
    res = requests.post(
        f'{applio_url}/gradio_api/call/run_infer_script',
        json=call_payload,
        timeout=min(30, timeout_sec),
    )
    res.raise_for_status()
    event_id = res.json().get('event_id')
    if not event_id:
        raise RuntimeError('Applio Gradio did not return an event_id')

    sse = requests.get(
        f'{applio_url}/gradio_api/call/run_infer_script/{event_id}',
        stream=True,
        timeout=timeout_sec,
    )
    sse.raise_for_status()
    output_ref = None
    event_type = ''
    for raw_line in sse.iter_lines(decode_unicode=True):
        if not raw_line:
            continue
        if raw_line.startswith('event:'):
            event_type = raw_line[6:].strip()
        elif raw_line.startswith('data:'):
            data_str = raw_line[5:].strip()
            if event_type == 'error':
                raise RuntimeError(f'Applio Gradio inference error: {data_str}')
            if event_type == 'complete':
                parsed = json.loads(data_str)
                if isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, dict) and item.get('path'):
                            output_ref = item['path']
                            break
                        if isinstance(item, str) and item.endswith(('.wav', '.mp3', '.flac')):
                            output_ref = item
                            break
                break
    if not output_ref:
        raise RuntimeError('Applio Gradio returned no output audio')

    dl_url = output_ref if str(output_ref).startswith('http') else f'{applio_url}/gradio_api/file={quote(str(output_ref))}'
    dl = requests.get(dl_url, timeout=min(60, timeout_sec))
    dl.raise_for_status()
    out_wav.write_bytes(dl.content)
    return out_wav


def _convert_chunk_rvc(
    chunk_wav: Path,
    out_wav: Path,
    *,
    applio_url: str,
    model_name: str,
    index_name: str,
    pitch: int,
    f0_method: str,
    index_rate: float,
    rms_mix_rate: float,
    protect: float,
    filter_radius: int,
    timeout_sec: int,
) -> Path:
    with chunk_wav.open('rb') as handle:
        resp = requests.post(
            f'{applio_url}/api/infer',
            files={'audio': (chunk_wav.name, handle, 'audio/wav')},
            data={
                'model_name': model_name,
                'index_name': index_name,
                'pitch': str(pitch),
                'f0_method': f0_method,
                'index_rate': str(index_rate),
                'rms_mix_rate': str(rms_mix_rate),
                'protect': str(protect),
                'filter_radius': str(filter_radius),
            },
            timeout=timeout_sec,
        )
    if resp.status_code in (404, 405):
        raw_out = out_wav.with_suffix('.gradio.wav')
        _convert_chunk_gradio(
            chunk_wav, raw_out,
            applio_url=applio_url, model_name=model_name, index_name=index_name,
            pitch=pitch, f0_method=f0_method, index_rate=index_rate,
            rms_mix_rate=rms_mix_rate, protect=protect, filter_radius=filter_radius,
            timeout_sec=timeout_sec,
        )
        return _convert_to_pcm_wav(raw_out, out_wav, trim_silence=False)
    if not resp.ok:
        detail = ''
        try:
            detail = str(resp.json().get('detail') or '')
        except Exception:  # noqa: BLE001
            detail = resp.text[:240]
        raise RuntimeError(f'Applio RVC HTTP {resp.status_code}: {detail}'.strip())
    if not resp.content:
        raise RuntimeError('Applio RVC returned empty audio payload')
    raw_out = out_wav.with_suffix('.raw.wav')
    raw_out.write_bytes(resp.content)
    return _convert_to_pcm_wav(raw_out, out_wav, trim_silence=False)


def convert_audio_rvc(
    input_wav: Path,
    output_wav: Path,
    *,
    applio_url: str,
    model_name: str,
    index_name: str = '',
    pitch: int = 0,
    f0_method: str = 'rmvpe',
    index_rate: float = 0.75,
    rms_mix_rate: float = 0.25,
    protect: float = 0.33,
    filter_radius: int = 3,
    timeout_sec: int = 120,
) -> Path:
    """Convert a WAV file using Applio RVC v2, chunking long audio to stay low-VRAM safe."""
    url = (applio_url or '').strip().rstrip('/')
    if not url.startswith(('http://', 'https://')):
        raise ValueError('Invalid Applio URL')
    if not model_name.strip():
        raise ValueError('RVC model_name is required')

    output_wav.parent.mkdir(parents=True, exist_ok=True)
    duration = probe_audio_duration(input_wav)
    if duration <= _RVC_CHUNK_SECONDS + 5.0:
        return _convert_chunk_rvc(
            input_wav, output_wav,
            applio_url=url, model_name=model_name, index_name=index_name,
            pitch=pitch, f0_method=f0_method, index_rate=index_rate,
            rms_mix_rate=rms_mix_rate, protect=protect, filter_radius=filter_radius,
            timeout_sec=timeout_sec,
        )

    with tempfile.TemporaryDirectory(prefix='ac-rvc-chunks-') as temp:
        temp_dir = Path(temp)
        converted_chunks: list[Path] = []
        offset = 0.0
        index = 0
        while offset < duration:
            chunk_len = min(_RVC_CHUNK_SECONDS, duration - offset)
            if chunk_len <= 0.05:
                break
            chunk_in = temp_dir / f'in_{index:03d}.wav'
            chunk_out = temp_dir / f'out_{index:03d}.wav'
            subprocess.run(
                [
                    get_ffmpeg_path(), '-v', 'error', '-y',
                    '-ss', f'{offset:.3f}', '-t', f'{chunk_len:.3f}',
                    '-i', str(input_wav),
                    '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2',
                    str(chunk_in),
                ],
                capture_output=True, text=True, check=True, timeout=60,
            )
            _convert_chunk_rvc(
                chunk_in, chunk_out,
                applio_url=url, model_name=model_name, index_name=index_name,
                pitch=pitch, f0_method=f0_method, index_rate=index_rate,
                rms_mix_rate=rms_mix_rate, protect=protect, filter_radius=filter_radius,
                timeout_sec=timeout_sec,
            )
            converted_chunks.append(chunk_out)
            offset += chunk_len
            index += 1

        concat_txt = temp_dir / 'chunks.txt'
        concat_txt.write_text(
            ''.join(f"file '{c.as_posix()}'\n" for c in converted_chunks),
            encoding='utf-8',
        )
        subprocess.run(
            [
                get_ffmpeg_path(), '-v', 'error', '-y',
                '-f', 'concat', '-safe', '0', '-i', str(concat_txt),
                '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2',
                str(output_wav),
            ],
            capture_output=True, text=True, check=True, timeout=120,
        )
    return output_wav


# ---------------------------------------------------------------------------
# Cue translation & timeline dubbing assembly
# ---------------------------------------------------------------------------


def _parse_dubbing_translation(result: Any, count: int) -> dict[int, str]:
    if not isinstance(result, dict):
        return {}
    raw = result.get('cues')
    if not isinstance(raw, list):
        raw = result.get('subtitles')
    if not isinstance(raw, list):
        return {}
    aligned: dict[int, str] = {}
    for idx, item in enumerate(raw, start=1):
        if isinstance(item, str):
            number, text = idx, item
        elif isinstance(item, dict):
            raw_n = item.get('n', item.get('id', item.get('index', idx)))
            try:
                number = int(raw_n)
            except (TypeError, ValueError):
                number = idx
            text = item.get('text')
        else:
            continue
        if isinstance(text, str) and text.strip() and 1 <= number <= count and number not in aligned:
            aligned[number] = text.strip()
    return aligned


def translate_cues_for_dubbing(
    cues: list[dict[str, Any]],
    target_language: str,
    warnings: list[str],
) -> list[dict[str, Any]]:
    """Translate clip cues into `target_language` for natural spoken voiceover."""
    if not cues or target_language == 'source':
        return cues

    from backend.services.studio.packaging import source_language
    texts = [str(c.get('text') or '').strip() for c in cues if str(c.get('text') or '').strip()]
    if texts and source_language(texts) == target_language:
        return cues

    from backend.core.job_budget import JobDurationExceeded, clip_step_budget
    from backend.services.studio.intelligence import text_json

    lang_name = LANGUAGE_DISPLAY_NAMES.get(target_language, target_language)
    prompt = _DUBBING_TRANSLATION_PROMPT.format(target_lang=lang_name)
    payload = {
        'target_language': lang_name,
        'cues': [{'n': idx, 'text': str(c.get('text') or '')} for idx, c in enumerate(cues, start=1)],
    }

    best: dict[int, str] = {}
    try:
        with clip_step_budget(180):
            for _ in range(2):
                aligned = _parse_dubbing_translation(text_json(prompt, payload), len(cues))
                if len(aligned) > len(best):
                    best = aligned
                if len(best) == len(cues):
                    break
    except (project_cancellation.ProjectDeleted, project_cancellation.JobStopped, project_cancellation.ServiceRestarted, JobDurationExceeded):
        raise
    except Exception as exc:  # noqa: BLE001 - fall back to source cue text if translation provider is unavailable
        logger.warning('Dubbing cue translation failed: %s', type(exc).__name__)
        if not best:
            warnings.append('voice.warn.translation_failed')
            return cues

    if len(best) < len(cues):
        warnings.append('voice.warn.translation_partial')

    translated: list[dict[str, Any]] = []
    for idx, cue in enumerate(cues, start=1):
        new_text = best.get(idx, cue.get('text', ''))
        translated.append({**cue, 'text': new_text})
    return translated


def _collect_timeline_cues(
    draft: Draft,
    entries: list[dict[str, Any]],
    target_language: str,
) -> tuple[list[dict[str, Any]], bool]:
    """Return `(cues_on_clip_clock, already_translated)`."""
    from backend.pipeline.quality import to_seconds
    from backend.services.studio.packaging_render import timeline

    rows = timeline(draft.scenes)
    already_translated = False
    raw_cues: list[tuple[float, float, str]] = []

    if (
        draft.packaging
        and draft.packaging.cues
        and draft.packaging.audience_language == target_language
        and draft.packaging.fallback_captions != 'source'
    ):
        already_translated = True
        raw_cues = [(float(c.start), float(c.end), str(c.text or '').strip()) for c in draft.packaging.cues]
    else:
        for entry in entries:
            s = to_seconds(entry.get('start_time'))
            e = to_seconds(entry.get('end_time'))
            txt = str(entry.get('text') or '').replace('\\N', ' ').strip()
            if txt and e > s:
                raw_cues.append((s, e, txt))

    placed: list[dict[str, Any]] = []
    for scene_start, scene_end, out_offset in rows:
        for c_start, c_end, text in raw_cues:
            if c_end <= scene_start or c_start >= scene_end:
                continue
            clipped_start = max(c_start, scene_start)
            clipped_end = min(c_end, scene_end)
            if clipped_end - clipped_start < 0.12:
                continue
            out_start = out_offset + (clipped_start - scene_start)
            out_end = out_offset + (clipped_end - scene_start)
            if placed and placed[-1]['text'] == text and abs(out_start - placed[-1]['end']) < 0.15:
                placed[-1]['end'] = out_end
                continue
            placed.append({'start': out_start, 'end': out_end, 'text': text})
    return placed, already_translated


def dubbing_dir(project_id: str) -> Path:
    from backend.services.studio.store import directory
    return directory(project_id) / 'output' / 'studio' / 'dubbing'


def safe_dubbing_file(project_id: str, filename: str) -> Path | None:
    if not _SAFE_WAV_NAME.match(filename or ''):
        return None
    root = dubbing_dir(project_id).resolve()
    candidate = (root / filename).resolve()
    if root not in candidate.parents or not candidate.is_file():
        return None
    return candidate


def build_dubbing_track(
    project_id: str,
    draft: Draft,
    entries: list[dict[str, Any]],
    total_duration: float,
    cfg: DraftVoiceDubbing,
    warnings: list[str],
    *,
    applio_url: str | None = None,
    max_speedup: float = 1.30,
    max_cues: int | None = None,
    filename: str | None = None,
) -> tuple[Path | None, str]:
    """Generate a full timeline-aligned dubbing WAV track for `draft`.

    Returns `(wav_path, provider_label)` where `provider_label` is `'edge_tts+rvc'` or `'edge_tts'`,
    or `(None, 'none')` if there are no cues to dub.
    """
    if not cfg.enabled:
        return None, 'none'

    timeline_cues, already_translated = _collect_timeline_cues(draft, entries, cfg.target_language)
    if not timeline_cues:
        warnings.append('voice.warn.no_cues')
        return None, 'none'

    if max_cues is not None and max_cues > 0:
        timeline_cues = timeline_cues[:max_cues]

    if not already_translated and cfg.target_language != 'source':
        timeline_cues = translate_cues_for_dubbing(timeline_cues, cfg.target_language, warnings)

    target_lang = cfg.target_language if cfg.target_language != 'source' else 'vi'
    voice = cfg.edge_voice.strip() or default_voice_for_language(target_lang)

    out_folder = dubbing_dir(project_id)
    out_folder.mkdir(parents=True, exist_ok=True)
    out_name = filename if filename and _SAFE_WAV_NAME.match(filename) else f'{draft.id}.wav'
    final_wav = out_folder / out_name

    effective_duration = float(total_duration)
    if max_cues is not None and timeline_cues:
        effective_duration = min(effective_duration, max(1.0, timeline_cues[-1]['end'] + 1.0))

    with tempfile.TemporaryDirectory(prefix='ac-dubbing-') as temp:
        temp_dir = Path(temp)
        placed_wavs: list[tuple[float, Path]] = []
        for idx, cue in enumerate(timeline_cues):
            project_cancellation.checkpoint(project_id)
            text = str(cue.get('text') or '').strip()
            if not text:
                continue
            start = float(cue['start'])
            end = float(cue['end'])
            next_start = float(timeline_cues[idx + 1]['start']) if idx + 1 < len(timeline_cues) else effective_duration
            max_slot = min(
                max(0.35, next_start - start - 0.04),
                max(0.35, effective_duration - start),
                max(0.45, (end - start) * 1.4),
            )
            raw_wav = temp_dir / f'raw_{idx:04d}.wav'
            aligned_wav = temp_dir / f'aligned_{idx:04d}.wav'
            try:
                synthesize_edge_tts(
                    text, raw_wav,
                    voice=voice, rate=cfg.edge_rate, pitch=cfg.edge_pitch,
                )
                align_cue_wav(raw_wav, aligned_wav, max_slot, max_speedup=max_speedup)
                placed_wavs.append((start, aligned_wav))
            except (project_cancellation.ProjectDeleted, project_cancellation.JobStopped, project_cancellation.ServiceRestarted):
                raise
            except Exception as exc:  # noqa: BLE001 - skip failed cue rather than aborting entire video
                logger.warning('Edge-TTS synthesis failed for cue %d: %s', idx, type(exc).__name__)

        if not placed_wavs:
            warnings.append('voice.warn.tts_failed')
            return None, 'none'

        edge_track = temp_dir / 'edge_track.wav'
        composite_dubbing_track(placed_wavs, effective_duration, edge_track)

        provider = 'edge_tts'
        if cfg.rvc_enabled:
            global_cfg = voice_dubbing_settings.load_settings()
            url = (applio_url or global_cfg.rvc.applio_url or 'http://applio:6969').strip()
            model_name = cfg.rvc_model.strip() or global_cfg.rvc.model_name.strip()
            index_name = cfg.rvc_index.strip() or global_cfg.rvc.index_name.strip()
            if not model_name:
                local_models = list_rvc_models(url)
                if local_models:
                    model_name = local_models[0]['model_path']
                    index_name = index_name or local_models[0].get('index_path', '')
            if not model_name:
                warnings.append('voice.warn.rvc_no_model')
                final_wav.write_bytes(edge_track.read_bytes())
            else:
                try:
                    convert_audio_rvc(
                        edge_track, final_wav,
                        applio_url=url,
                        model_name=model_name,
                        index_name=index_name,
                        pitch=cfg.rvc_pitch,
                        f0_method=cfg.rvc_f0_method,
                        index_rate=cfg.rvc_index_rate,
                        rms_mix_rate=cfg.rvc_rms_mix_rate,
                        protect=cfg.rvc_protect,
                        filter_radius=global_cfg.rvc.filter_radius,
                        timeout_sec=global_cfg.rvc.timeout_sec,
                    )
                    provider = 'edge_tts+rvc'
                except Exception as exc:  # noqa: BLE001 - degrade gracefully to Edge-TTS if Applio fails
                    logger.warning('Applio RVC conversion failed, using Edge-TTS fallback: %s', exc)
                    warnings.append('voice.warn.rvc_fallback')
                    final_wav.write_bytes(edge_track.read_bytes())
        else:
            final_wav.write_bytes(edge_track.read_bytes())

    return final_wav, provider
