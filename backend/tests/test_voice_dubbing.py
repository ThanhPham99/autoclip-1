"""Tests for Edge-TTS + Applio RVC v2 voice dubbing, settings, API, and audio mixing."""
from __future__ import annotations

import io
import json
import math
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from types import SimpleNamespace
import wave

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from backend.api.v1.voice_dubbing import router as voice_dubbing_router
from backend.services import voice_dubbing, voice_dubbing_settings
from backend.services.studio import audio as studio_audio
from backend.services.studio import models as studio_models
from backend.services.studio import packaging as studio_packaging
from backend.services.studio import render as studio_render


def _write_sine_wav(path: Path, *, duration_sec: float = 0.6, freq: float = 440.0, sample_rate: int = 48000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = int(sample_rate * duration_sec)
    with wave.open(str(path), 'wb') as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_frames):
            val = int(8000 * math.sin(2.0 * math.pi * freq * i / sample_rate))
            frames += struct.pack('<hh', val, val)
        wf.writeframes(bytes(frames))
    return path


def test_settings_persistence_env_default_and_corruption_recovery(tmp_path, monkeypatch):
    cfg_path = tmp_path / 'voice-dubbing.json'
    monkeypatch.setattr(voice_dubbing_settings, 'settings_path', lambda: cfg_path)
    monkeypatch.setenv('APPLIO_API_URL', 'http://127.0.0.1:7777/')

    default = voice_dubbing_settings.load_settings()
    assert default.enabled is False
    assert default.target_language == 'vi'
    assert default.edge_voice == 'vi-VN-HoaiMyNeural'
    assert default.rvc.applio_url == 'http://127.0.0.1:7777'

    updated = voice_dubbing_settings.VoiceDubbingSettings(
        enabled=True,
        target_language='vi',
        edge_voice='vi-VN-NamMinhNeural',
        edge_rate='+10%',
        edge_pitch='-5Hz',
        original_audio_mode='mute',
        original_audio_gain_db=-24.0,
        rvc=voice_dubbing_settings.RvcConfig(
            enabled=True,
            applio_url='http://applio:6969',
            model_name='nam/nam_v2.pth',
            pitch=-2,
            f0_method='fcpe',
        ),
    )
    saved = voice_dubbing_settings.save_settings(updated)
    assert saved.rvc.model_name == 'nam/nam_v2.pth'
    reloaded = voice_dubbing_settings.load_settings()
    assert reloaded.enabled is True
    assert reloaded.edge_voice == 'vi-VN-NamMinhNeural'
    assert reloaded.original_audio_mode == 'mute'
    assert reloaded.rvc.f0_method == 'fcpe'

    draft_dict = voice_dubbing_settings.to_draft_config(reloaded)
    validated_draft_cfg = studio_models.DraftVoiceDubbing.model_validate(draft_dict)
    assert validated_draft_cfg.rvc_enabled is True
    assert validated_draft_cfg.rvc_model == 'nam/nam_v2.pth'

    # Corrupted JSON falls back cleanly
    cfg_path.write_text('{not valid json', encoding='utf-8')
    recovered = voice_dubbing_settings.load_settings()
    assert recovered.enabled is False


def test_language_expansion_and_vietnamese_detection():
    assert studio_packaging.source_language(['Xin chào mọi người, hôm nay chúng ta nói về AI.']) == 'vi'
    assert studio_packaging.source_language(['Hello everyone, today we are talking about artificial intelligence.']) == 'en'
    assert studio_packaging.source_language(['今天我们来聊聊人工智能的最新进展。']) == 'zh'
    assert studio_packaging.source_language(['こんにちは、今日はAIについて話します。']) == 'ja'
    assert studio_packaging.source_language(['안녕하세요 여러분 오늘은 AI 이야기를 해볼게요']) == 'ko'

    assert studio_render._needs_translation('vi', '', [{'text': 'Hello world, how are you doing today?'}]) is True
    assert studio_render._needs_translation('vi', '', [{'text': 'Xin chào, hôm nay trời rất đẹp và mát mẻ.'}]) is False

    # Legacy Draft without voice_dubbing stays valid
    legacy = studio_models.Draft.model_validate({
        'id': 'd1',
        'title': 'Test Draft',
        'scenes': [{'id': 's1', 'start': 0.0, 'end': 5.0}],
    })
    assert legacy.voice_dubbing is None

    # Packaging with Vietnamese audience_language validates without TITLE_LIMIT KeyError
    pkg = studio_models.Packaging.model_validate({
        'version': 2,
        'template': 'editorial',
        'audience_language': 'vi',
        'source_language': 'en',
        'title_lines': ['Tiêu đề tiếng Việt'],
        'cues': [{'start': 0.0, 'end': 2.0, 'text': 'Xin chào các bạn'}],
    })
    assert pkg.audience_language == 'vi'


def test_rvc_model_scan_upload_and_path_traversal_guard(tmp_path, monkeypatch):
    models_dir = tmp_path / 'rvc_models'
    monkeypatch.setattr(voice_dubbing_settings, 'rvc_models_dir', lambda: models_dir)

    saved = voice_dubbing.save_uploaded_rvc_model(
        'voice_a.pth',
        b'fake-pth-weights',
        index_filename='added_voice_a.index',
        index_bytes=b'fake-index-bytes',
        folder_name='voice_a',
    )
    assert saved['model_path'] == 'voice_a/voice_a.pth'
    assert saved['index_path'] == 'voice_a/added_voice_a.index'

    listed = voice_dubbing.list_rvc_models()
    assert len(listed) == 1
    assert listed[0]['model_path'] == 'voice_a/voice_a.pth'
    assert listed[0]['index_path'] == 'voice_a/added_voice_a.index'

    with pytest.raises(ValueError):
        voice_dubbing.save_uploaded_rvc_model('../escape.pth', b'abc')
    with pytest.raises(ValueError):
        voice_dubbing.save_uploaded_rvc_model('not_weights.txt', b'abc')


def test_atempo_chain_and_applio_health_and_fallback(tmp_path, monkeypatch):
    assert voice_dubbing.atempo_filter_chain(1.0) == ''
    assert voice_dubbing.atempo_filter_chain(1.3) == 'atempo=1.3000'
    assert voice_dubbing.atempo_filter_chain(3.0) == 'atempo=2.0000,atempo=1.5000'

    # Mock Applio /health success
    monkeypatch.setattr(
        voice_dubbing.requests,
        'get',
        lambda url, timeout=5.0: SimpleNamespace(
            ok=True,
            status_code=200,
            headers={'content-type': 'application/json'},
            json=lambda: {'ok': True, 'engine': 'applio-sidecar', 'device': 'cpu', 'models_count': 2},
        ),
    )
    health = voice_dubbing.check_applio_health('http://applio:6969')
    assert health['ok'] is True
    assert health['engine'] == 'applio-sidecar'
    assert health['models_count'] == 2


@pytest.mark.skipif(not shutil.which('ffmpeg') or not shutil.which('ffprobe'), reason='ffmpeg/ffprobe required')
def test_composite_dubbing_track_and_audio_mix_with_ffmpeg(tmp_path):
    cue1 = _write_sine_wav(tmp_path / 'cue1.wav', duration_sec=0.4, freq=440.0)
    cue2 = _write_sine_wav(tmp_path / 'cue2.wav', duration_sec=0.4, freq=660.0)
    dub_wav = tmp_path / 'dub_track.wav'
    voice_dubbing.composite_dubbing_track([(0.1, cue1), (1.0, cue2)], 2.0, dub_wav)
    assert dub_wav.is_file()
    dur = voice_dubbing.probe_audio_duration(dub_wav)
    assert abs(dur - 2.0) < 0.15

    # Mix ducked original + dubbing using audio.mix_dubbing_filter
    orig_wav = _write_sine_wav(tmp_path / 'orig.wav', duration_sec=2.0, freq=220.0)
    mixed_m4a = tmp_path / 'mixed.m4a'
    duck_graph = studio_audio.mix_dubbing_filter(
        has_original=True,
        original_mode='duck',
        original_gain_db=-18.0,
        dubbing_gain_db=0.0,
    )
    subprocess.run(
        [
            'ffmpeg', '-v', 'error', '-y',
            '-i', str(orig_wav), '-i', str(dub_wav),
            '-filter_complex', duck_graph, '-map', '[audioout]',
            '-c:a', 'aac', str(mixed_m4a),
        ],
        check=True, capture_output=True, text=True, timeout=30,
    )
    assert mixed_m4a.is_file() and mixed_m4a.stat().st_size > 0

    mute_m4a = tmp_path / 'muted.m4a'
    mute_graph = studio_audio.mix_dubbing_filter(
        has_original=True,
        original_mode='mute',
        original_gain_db=-18.0,
        dubbing_gain_db=2.0,
    )
    subprocess.run(
        [
            'ffmpeg', '-v', 'error', '-y',
            '-i', str(orig_wav), '-i', str(dub_wav),
            '-filter_complex', mute_graph, '-map', '[audioout]',
            '-c:a', 'aac', str(mute_m4a),
        ],
        check=True, capture_output=True, text=True, timeout=30,
    )
    assert mute_m4a.is_file() and mute_m4a.stat().st_size > 0


def test_build_dubbing_track_end_to_end_with_rvc_fallback(tmp_path, monkeypatch):
    from backend.services.studio import store as studio_store

    proj_dir = tmp_path / 'proj1'
    proj_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(studio_store, 'directory', lambda pid: proj_dir)
    monkeypatch.setattr(voice_dubbing, 'dubbing_dir', lambda pid: proj_dir / 'output' / 'studio' / 'dubbing')
    monkeypatch.setattr(voice_dubbing, 'translate_cues_for_dubbing', lambda cues, lang, w: [{**c, 'text': 'Xin chào Việt Nam'} for c in cues])

    # Mock Edge-TTS + FFmpeg calls when testing logic fast
    def fake_synth(text, out_wav, **kwargs):
        return _write_sine_wav(out_wav, duration_sec=0.35)

    monkeypatch.setattr(voice_dubbing, 'synthesize_edge_tts', fake_synth)
    if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
        monkeypatch.setattr(voice_dubbing, 'align_cue_wav', lambda raw, out, slot, max_speedup=1.3: (out.write_bytes(raw.read_bytes()), 0.35)[1])
        monkeypatch.setattr(voice_dubbing, 'composite_dubbing_track', lambda placed, total, out: (out.parent.mkdir(parents=True, exist_ok=True), _write_sine_wav(out, duration_sec=total))[1])

    # Force RVC conversion error to test graceful fallback to Edge-TTS
    monkeypatch.setattr(voice_dubbing, 'convert_audio_rvc', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('Applio offline')))

    draft = studio_models.Draft(
        id='d1',
        title='Demo',
        scenes=[studio_models.Scene(id='s1', start=0.0, end=2.0)],
        voice_dubbing=studio_models.DraftVoiceDubbing(
            enabled=True,
            target_language='vi',
            edge_voice='vi-VN-HoaiMyNeural',
            rvc_enabled=True,
            rvc_model='my_voice.pth',
        ),
    )
    entries = [{'start_time': '00:00:00,200', 'end_time': '00:00:01,500', 'text': 'Hello Vietnam'}]
    warnings: list[str] = []
    wav_path, provider = voice_dubbing.build_dubbing_track(
        'proj1', draft, entries, 2.0, draft.voice_dubbing, warnings, applio_url='http://applio:6969',
    )
    assert wav_path is not None and wav_path.is_file()
    assert provider == 'edge_tts'
    assert 'voice.warn.rvc_fallback' in warnings


def test_voice_dubbing_api_routes(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(voice_dubbing_router, prefix='/api/v1/voice-dubbing')
    client = TestClient(app)

    monkeypatch.setattr(
        voice_dubbing,
        'synthesize_edge_tts',
        lambda text, out_wav, **k: _write_sine_wav(out_wav, duration_sec=0.3),
    )

    res = client.get('/api/v1/voice-dubbing/settings')
    assert res.status_code == 200
    assert res.json()['target_language'] == 'vi'

    res_put = client.put('/api/v1/voice-dubbing/settings', json={
        **res.json(),
        'enabled': True,
        'target_language': 'vi',
        'edge_voice': 'vi-VN-NamMinhNeural',
    })
    assert res_put.status_code == 200
    assert res_put.json()['enabled'] is True

    res_voices = client.get('/api/v1/voice-dubbing/voices?language=vi')
    assert res_voices.status_code == 200
    assert any(v['id'] == 'vi-VN-HoaiMyNeural' for v in res_voices.json()['voices'])

    res_up = client.post(
        '/api/v1/voice-dubbing/rvc/models/upload',
        files={'model_file': ('test_singer.pth', io.BytesIO(b'pth-bytes'), 'application/octet-stream')},
    )
    assert res_up.status_code == 200
    assert res_up.json()['model']['model_path'] == 'test_singer/test_singer.pth'

    res_models = client.get('/api/v1/voice-dubbing/rvc/models')
    assert res_models.status_code == 200
    assert any(m['name'] == 'test_singer' for m in res_models.json()['models'])

    res_prev = client.post('/api/v1/voice-dubbing/preview', json={
        'target_language': 'vi',
        'edge_voice': 'vi-VN-HoaiMyNeural',
        'edge_rate': '+0%',
        'edge_pitch': '+0Hz',
        'rvc_enabled': False,
    })
    assert res_prev.status_code == 200
    assert res_prev.headers['content-type'].startswith('audio/wav')
    assert res_prev.headers['x-dubbing-provider'] == 'edge_tts'
    assert 'x-dubbing-warning' in res_prev.headers.get('access-control-expose-headers', '').lower()
    assert 'x-dubbing-provider' in res_prev.headers.get('access-control-expose-headers', '').lower()
    assert len(res_prev.content) > 44

    # Delete uploaded model + verify cleanup and security checks
    res_up_idx = client.post(
        '/api/v1/voice-dubbing/rvc/models/upload',
        files={
            'model_file': ('temp_voice.pth', io.BytesIO(b'pth-bytes'), 'application/octet-stream'),
            'index_file': ('temp_voice.index', io.BytesIO(b'idx-bytes'), 'application/octet-stream'),
        },
    )
    assert res_up_idx.status_code == 200
    rel_model = res_up_idx.json()['model']['model_path']
    client.put('/api/v1/voice-dubbing/settings', json={
        **res.json(),
        'rvc': {**res.json()['rvc'], 'model_name': rel_model, 'index_name': 'temp_voice/temp_voice.index'},
    })
    res_del = client.delete('/api/v1/voice-dubbing/rvc/models', params={'model_path': rel_model})
    assert res_del.status_code == 200
    assert res_del.json()['deleted'] is True
    assert client.get('/api/v1/voice-dubbing/settings').json()['rvc']['model_name'] == ''
    assert client.delete('/api/v1/voice-dubbing/rvc/models', params={'model_path': rel_model}).status_code == 404
    assert client.delete('/api/v1/voice-dubbing/rvc/models', params={'model_path': '../escape.pth'}).status_code == 422


def test_synthesize_edge_tts_retries_transient_errors_and_skips_validation_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(voice_dubbing.time, 'sleep', lambda _sec: None)
    monkeypatch.setattr(voice_dubbing, '_convert_to_pcm_wav', lambda src, dst, trim_silence=True: _write_sine_wav(dst, duration_sec=0.2))

    attempts = {'n': 0}

    async def flaky_save(text, voice, rate, pitch, volume, mp3_path):
        attempts['n'] += 1
        if attempts['n'] < 3:
            raise RuntimeError('ConnectionClosedBeforeAudio')
        mp3_path.write_bytes(b'fake-mp3-data')

    monkeypatch.setattr(voice_dubbing, '_edge_save_mp3', flaky_save)
    out = tmp_path / 'retry.wav'
    voice_dubbing.synthesize_edge_tts('Xin chao', out)
    assert attempts['n'] == 3
    assert out.is_file()

    # UserFacingError / ValueError should fail immediately without retrying
    user_err_attempts = {'n': 0}

    async def missing_pkg(*_a):
        user_err_attempts['n'] += 1
        raise voice_dubbing.UserFacingError('edge-tts missing')

    monkeypatch.setattr(voice_dubbing, '_edge_save_mp3', missing_pkg)
    with pytest.raises(voice_dubbing.UserFacingError):
        voice_dubbing.synthesize_edge_tts('Xin chao', tmp_path / 'fail.wav')
    assert user_err_attempts['n'] == 1

    with pytest.raises(ValueError):
        voice_dubbing.synthesize_edge_tts('   ', tmp_path / 'empty.wav')


def test_safe_dubbing_file_and_jobs_strategy_snapshot(tmp_path, monkeypatch):
    from backend.services.studio import jobs as studio_jobs

    dub_root = tmp_path / 'proj' / 'output' / 'studio' / 'dubbing'
    dub_root.mkdir(parents=True, exist_ok=True)
    valid_wav = _write_sine_wav(dub_root / 'preview-d1.wav', duration_sec=0.2)
    monkeypatch.setattr(voice_dubbing, 'dubbing_dir', lambda pid: dub_root)

    assert voice_dubbing.safe_dubbing_file('proj', 'preview-d1.wav') == valid_wav.resolve()
    assert voice_dubbing.safe_dubbing_file('proj', '../escape.wav') is None
    assert voice_dubbing.safe_dubbing_file('proj', 'preview-d1.mp3') is None

    dub_payload = voice_dubbing_settings.to_draft_config(
        voice_dubbing_settings.VoiceDubbingSettings(enabled=True, target_language='vi')
    )
    assert studio_jobs._snapshotted_voice_dubbing({'voice_dubbing': dub_payload}) == dub_payload
    assert studio_jobs._snapshotted_voice_dubbing({'voice_dubbing': {**dub_payload, 'enabled': False}}) is None

    base_draft = {
        'id': 'd1',
        'title': 'Test',
        'scenes': [{'id': 's1', 'start': 0.0, 'end': 5.0}],
    }
    applied = studio_jobs._apply_strategy(base_draft, 'douyin', voice_dubbing=dub_payload)
    assert applied.voice_dubbing is not None
    assert applied.voice_dubbing.enabled is True
    assert applied.voice_dubbing.target_language == 'vi'

    # Explicit per-draft voice_dubbing override is preserved
    custom_override = {**dub_payload, 'edge_voice': 'vi-VN-NamMinhNeural'}
    overridden = studio_jobs._apply_strategy(
        {**base_draft, 'voice_dubbing': custom_override},
        'douyin',
        voice_dubbing=dub_payload,
    )
    assert overridden.voice_dubbing is not None
    assert overridden.voice_dubbing.edge_voice == 'vi-VN-NamMinhNeural'
