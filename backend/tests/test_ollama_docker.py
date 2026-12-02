"""Tests for Docker-internal Ollama integration and in-app model management API."""
from __future__ import annotations

import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.api.v1.settings import router as settings_router
from backend.core import llm_providers, local_presets, provider_url


def test_docker_ollama_hosts_recognized_as_local_urls(monkeypatch):
    assert llm_providers.is_local_url('http://ollama:11434/v1') is True
    assert llm_providers.is_local_url('http://autoclip-ollama:11434/v1') is True
    assert llm_providers.is_local_url('https://api.openai.com/v1') is False
    assert provider_url.normalize_provider_base_url('http://ollama:11434/v1', 'ollama') == 'http://ollama:11434/v1'

    monkeypatch.delenv('OLLAMA_BASE_URL', raising=False)
    assert local_presets.resolve_provider('ollama') == ('openai', 'http://localhost:11434/v1', 'ollama')

    monkeypatch.setenv('OLLAMA_BASE_URL', 'http://ollama:11434/v1')
    assert local_presets.resolve_provider('ollama') == ('openai', 'http://ollama:11434/v1', 'ollama')
    assert local_presets.resolve_provider('ollama', 'http://192.168.1.9:11434/v1') == ('openai', 'http://192.168.1.9:11434/v1', 'ollama')


def test_ollama_detect_pull_and_delete_endpoints(monkeypatch):
    import httpx

    monkeypatch.setenv('OLLAMA_BASE_URL', 'http://ollama:11434/v1')
    app = FastAPI()
    app.include_router(settings_router, prefix='/api/v1')
    client = TestClient(app)

    seen_urls: list[str] = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url):
            seen_urls.append(url)
            payload = {
                'models': [
                    {
                        'name': 'qwen2.5:3b',
                        'size': 2_048_000_000,
                        'details': {'parameter_size': '3.1B', 'quantization_level': 'Q4_K_M'},
                    }
                ]
            }
            return SimpleNamespace(status_code=200, content=b'1', json=lambda: payload)

        def request(self, method, url, json=None):
            seen_urls.append(f'{method} {url} {json}')
            return SimpleNamespace(status_code=200, text='')

    class FakeStreamResponse:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_lines(self):
            yield json.dumps({'status': 'pulling manifest'})
            yield json.dumps({'status': 'downloading', 'completed': 50, 'total': 100})
            yield json.dumps({'status': 'success', 'done': True})

    monkeypatch.setattr(httpx, 'Client', FakeClient)
    monkeypatch.setattr(httpx, 'stream', lambda method, url, json=None, **kw: FakeStreamResponse())

    # Default (no base_url) or browser localhost falls back to OLLAMA_BASE_URL (http://ollama:11434)
    res_detect = client.get('/api/v1/settings/ollama/detect', params={'base_url': 'http://127.0.0.1:11434/v1'})
    assert res_detect.status_code == 200
    body = res_detect.json()
    assert body['available'] is True
    assert body['base_url'] == 'http://ollama:11434/v1'
    assert body['models'] == ['qwen2.5:3b']
    assert body['model_details'][0]['parameter_size'] == '3.1B'
    assert seen_urls[0] == 'http://ollama:11434/api/tags'

    # Pull SSE works
    res_pull = client.post('/api/v1/settings/ollama/pull', json={'model': 'qwen2.5:3b', 'base_url': ''})
    assert res_pull.status_code == 200
    assert '"done": true' in res_pull.text

    # Delete model works
    res_del = client.delete('/api/v1/settings/ollama/models', params={'model': 'qwen2.5:3b'})
    assert res_del.status_code == 200
    assert res_del.json() == {'ok': True, 'deleted': 'qwen2.5:3b'}

    # Non-local URL is rejected
    res_bad = client.delete('/api/v1/settings/ollama/models', params={'model': 'qwen2.5:3b', 'base_url': 'https://evil.example.com/v1'})
    assert res_bad.status_code == 400
