"""Global voice dubbing defaults (Edge-TTS + Applio RVC v2).

Stored atomically under the active data directory as ``voice-dubbing.json``
so desktop, CLI, Docker API, and Celery workers share one configuration.
"""
from __future__ import annotations

import logging
import os
import re
import uuid
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

logger = logging.getLogger(__name__)
_unreadable_logged = False

_RATE_RE = re.compile(r'^[+-]\d{1,3}%$')
_PITCH_RE = re.compile(r'^[+-]\d{1,3}Hz$')

TargetLanguage = Literal['vi', 'en', 'zh', 'ja', 'ko', 'es', 'fr', 'de', 'th']
F0Method = Literal['rmvpe', 'fcpe', 'pm', 'harvest', 'crepe']
OriginalAudioMode = Literal['duck', 'mute']


class RvcConfig(BaseModel):
    """Applio / RVC v2 voice conversion settings."""

    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    enabled: bool = True
    applio_url: str = Field(default='http://applio:6969', max_length=300)
    model_name: str = Field(default='', max_length=240)
    index_name: str = Field(default='', max_length=240)
    pitch: int = Field(default=0, ge=-24, le=24)
    f0_method: F0Method = 'rmvpe'
    index_rate: float = Field(default=0.75, ge=0.0, le=1.0)
    rms_mix_rate: float = Field(default=0.25, ge=0.0, le=1.0)
    protect: float = Field(default=0.33, ge=0.0, le=0.5)
    filter_radius: int = Field(default=3, ge=0, le=7)
    timeout_sec: int = Field(default=120, ge=10, le=600)

    @field_validator('applio_url')
    @classmethod
    def normalize_url(cls, value: str) -> str:
        cleaned = value.strip().rstrip('/')
        if cleaned and not cleaned.startswith(('http://', 'https://')):
            raise ValueError('Applio URL must start with http:// or https://')
        return cleaned or 'http://applio:6969'

    @field_validator('model_name', 'index_name')
    @classmethod
    def clean_model_ref(cls, value: str) -> str:
        return value.strip().replace('\\', '/')


class VoiceDubbingSettings(BaseModel):
    """Persisted global defaults for Edge-TTS + Applio RVC v2 dubbing."""

    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)

    enabled: bool = False
    target_language: TargetLanguage = 'vi'
    edge_voice: str = Field(default='vi-VN-HoaiMyNeural', min_length=1, max_length=120)
    edge_rate: str = Field(default='+0%', max_length=12)
    edge_pitch: str = Field(default='+0Hz', max_length=12)
    edge_volume: str = Field(default='+0%', max_length=12)
    original_audio_mode: OriginalAudioMode = 'duck'
    original_audio_gain_db: float = Field(default=-18.0, ge=-36.0, le=0.0)
    dubbing_gain_db: float = Field(default=0.0, ge=-12.0, le=12.0)
    max_speedup: float = Field(default=1.30, ge=1.0, le=2.0)
    rvc: RvcConfig = Field(default_factory=RvcConfig)

    @field_validator('edge_voice')
    @classmethod
    def clean_voice(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError('Edge-TTS voice cannot be blank')
        return cleaned

    @field_validator('edge_rate', 'edge_volume')
    @classmethod
    def valid_percent_delta(cls, value: str) -> str:
        cleaned = value.strip()
        if not _RATE_RE.match(cleaned):
            raise ValueError('Must be formatted like +0%, +15%, or -10%')
        return cleaned

    @field_validator('edge_pitch')
    @classmethod
    def valid_pitch_delta(cls, value: str) -> str:
        cleaned = value.strip()
        if not _PITCH_RE.match(cleaned):
            raise ValueError('Must be formatted like +0Hz, +10Hz, or -10Hz')
        return cleaned


def settings_path() -> Path:
    from backend.core.path_utils import get_data_directory
    return get_data_directory() / 'voice-dubbing.json'


def rvc_models_dir() -> Path:
    from backend.core.path_utils import get_data_directory
    return get_data_directory() / 'rvc_models'


def _default_settings() -> VoiceDubbingSettings:
    env_url = os.getenv('APPLIO_API_URL', '').strip()
    if env_url:
        return VoiceDubbingSettings(rvc=RvcConfig(applio_url=env_url))
    return VoiceDubbingSettings()


def _warn_unreadable() -> None:
    global _unreadable_logged
    if _unreadable_logged:
        return
    _unreadable_logged = True
    logger.warning('voice-dubbing.json is unreadable; using defaults')


def load_settings() -> VoiceDubbingSettings:
    path = settings_path()
    if not path.exists():
        return _default_settings()
    try:
        loaded = VoiceDubbingSettings.model_validate_json(path.read_text(encoding='utf-8'))
        return loaded
    except (OSError, ValueError):
        _warn_unreadable()
        return _default_settings()


def save_settings(settings: VoiceDubbingSettings) -> VoiceDubbingSettings:
    validated = VoiceDubbingSettings.model_validate(settings.model_dump())
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f'.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_text(validated.model_dump_json(indent=2), encoding='utf-8')
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return validated


def to_draft_config(settings: VoiceDubbingSettings) -> dict:
    """Convert global settings into a DraftVoiceDubbing dictionary."""
    return {
        'enabled': settings.enabled,
        'target_language': settings.target_language,
        'edge_voice': settings.edge_voice,
        'edge_rate': settings.edge_rate,
        'edge_pitch': settings.edge_pitch,
        'original_audio_mode': settings.original_audio_mode,
        'original_audio_gain_db': settings.original_audio_gain_db,
        'dubbing_gain_db': settings.dubbing_gain_db,
        'rvc_enabled': settings.rvc.enabled,
        'rvc_model': settings.rvc.model_name,
        'rvc_index': settings.rvc.index_name,
        'rvc_pitch': settings.rvc.pitch,
        'rvc_index_rate': settings.rvc.index_rate,
        'rvc_f0_method': settings.rvc.f0_method,
        'rvc_rms_mix_rate': settings.rvc.rms_mix_rate,
        'rvc_protect': settings.rvc.protect,
    }
