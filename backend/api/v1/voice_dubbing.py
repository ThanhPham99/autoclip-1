"""API endpoints for Edge-TTS + Applio RVC v2 voice dubbing settings, models, and previews."""
from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import Literal, Optional

from fastapi import APIRouter, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from backend.core.failure_codes import UserFacingError
from backend.services import voice_dubbing, voice_dubbing_settings

logger = logging.getLogger(__name__)

router = APIRouter()


class ApplioTestRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    applio_url: Optional[str] = Field(default=None, max_length=300)


class VoicePreviewRequest(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    text: str = Field(default='', max_length=600)
    target_language: str = Field(default='vi', max_length=16)
    edge_voice: str = Field(default='', max_length=120)
    edge_rate: str = Field(default='+0%', pattern=r'^[+-]\d{1,3}%$', max_length=12)
    edge_pitch: str = Field(default='+0Hz', pattern=r'^[+-]\d{1,3}Hz$', max_length=12)
    rvc_enabled: bool = False
    applio_url: str = Field(default='', max_length=300)
    rvc_model: str = Field(default='', max_length=240)
    rvc_index: str = Field(default='', max_length=240)
    rvc_pitch: int = Field(default=0, ge=-24, le=24)
    rvc_f0_method: Literal['rmvpe', 'fcpe', 'pm', 'harvest', 'crepe'] = 'rmvpe'
    rvc_index_rate: float = Field(default=0.75, ge=0.0, le=1.0)
    rvc_rms_mix_rate: float = Field(default=0.25, ge=0.0, le=1.0)
    rvc_protect: float = Field(default=0.33, ge=0.0, le=0.5)


@router.get('/settings')
def get_voice_dubbing_settings():
    return voice_dubbing_settings.load_settings()


@router.put('/settings')
def update_voice_dubbing_settings(body: voice_dubbing_settings.VoiceDubbingSettings):
    return voice_dubbing_settings.save_settings(body)


@router.get('/voices')
def list_voices(
    language: Optional[str] = Query(default=None, max_length=16),
    live: bool = Query(default=False),
):
    return {
        'languages': voice_dubbing.DUBBING_LANGUAGES,
        'voices': voice_dubbing.list_edge_voices(language, live=live),
    }


@router.get('/rvc/models')
def list_rvc_models(applio_url: Optional[str] = Query(default=None, max_length=300)):
    cfg = voice_dubbing_settings.load_settings()
    url = applio_url if applio_url is not None else cfg.rvc.applio_url
    return {
        'models': voice_dubbing.list_rvc_models(url),
        'models_dir': str(voice_dubbing_settings.rvc_models_dir()),
    }


@router.post('/rvc/models/upload')
async def upload_rvc_model(
    model_file: UploadFile = File(...),
    index_file: Optional[UploadFile] = File(default=None),
    folder_name: str = Form(default=''),
):
    model_bytes = await model_file.read()
    index_bytes = await index_file.read() if index_file is not None else None
    try:
        saved = voice_dubbing.save_uploaded_rvc_model(
            model_file.filename or '',
            model_bytes,
            index_filename=index_file.filename if index_file is not None else None,
            index_bytes=index_bytes,
            folder_name=folder_name or None,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return {'ok': True, 'model': saved}


@router.delete('/rvc/models')
def delete_rvc_model(model_path: str = Query(..., min_length=1, max_length=240)):
    try:
        deleted = voice_dubbing.delete_local_rvc_model(model_path)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    return {'ok': True, **deleted}


@router.post('/rvc/test')
def test_applio_connection(body: ApplioTestRequest | None = None):
    cfg = voice_dubbing_settings.load_settings()
    url = (body.applio_url if body and body.applio_url else cfg.rvc.applio_url)
    return voice_dubbing.check_applio_health(url)


@router.post('/preview')
def preview_voice(body: VoicePreviewRequest):
    cfg = voice_dubbing_settings.load_settings()
    lang = body.target_language or cfg.target_language or 'vi'
    voice = body.edge_voice.strip() or voice_dubbing.default_voice_for_language(lang)
    text = body.text.strip() or voice_dubbing.sample_text_for_language(lang)

    with tempfile.TemporaryDirectory(prefix='ac-voice-preview-') as temp:
        temp_dir = Path(temp)
        raw_wav = temp_dir / 'edge.wav'
        try:
            voice_dubbing.synthesize_edge_tts(
                text,
                raw_wav,
                voice=voice,
                rate=body.edge_rate,
                pitch=body.edge_pitch,
            )
        except UserFacingError as exc:
            raise HTTPException(422, str(exc)) from None
        except Exception as exc:  # noqa: BLE001
            logger.warning('Edge-TTS preview failed: %s', type(exc).__name__)
            raise HTTPException(502, f'Edge-TTS preview failed: {type(exc).__name__}') from None

        out_wav = raw_wav
        provider = 'edge_tts'
        warning = ''
        if body.rvc_enabled:
            model_name = body.rvc_model.strip() or cfg.rvc.model_name.strip()
            index_name = body.rvc_index.strip() or cfg.rvc.index_name.strip()
            url = body.applio_url.strip() or cfg.rvc.applio_url
            if not model_name:
                warning = 'voice.warn.rvc_no_model'
            else:
                rvc_wav = temp_dir / 'rvc.wav'
                try:
                    voice_dubbing.convert_audio_rvc(
                        raw_wav,
                        rvc_wav,
                        applio_url=url,
                        model_name=model_name,
                        index_name=index_name,
                        pitch=body.rvc_pitch,
                        f0_method=body.rvc_f0_method,
                        index_rate=body.rvc_index_rate,
                        rms_mix_rate=body.rvc_rms_mix_rate,
                        protect=body.rvc_protect,
                        filter_radius=cfg.rvc.filter_radius,
                        timeout_sec=cfg.rvc.timeout_sec,
                    )
                    out_wav = rvc_wav
                    provider = 'edge_tts+rvc'
                except Exception as exc:  # noqa: BLE001
                    logger.warning('Applio RVC preview fallback: %s', exc)
                    warning = 'voice.warn.rvc_fallback'

        headers = {
            'Cache-Control': 'no-store',
            'X-Dubbing-Provider': provider,
            'Access-Control-Expose-Headers': 'X-Dubbing-Provider, X-Dubbing-Warning',
        }
        if warning:
            headers['X-Dubbing-Warning'] = warning
        return Response(content=out_wav.read_bytes(), media_type='audio/wav', headers=headers)
