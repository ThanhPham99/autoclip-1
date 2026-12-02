"""Tests for Google Colab packaging scripts, SQLite Drive sync, and notebook structure."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import subprocess

from colab import sqlite_drive_sync

ROOT = Path(__file__).resolve().parents[2]


def test_sqlite_drive_sync_backup_and_restore(tmp_path):
    local_db = tmp_path / 'runtime' / 'autoclip.db'
    drive_db = tmp_path / 'drive' / 'autoclip.db'

    # Missing Drive DB is a clean no-op restore
    assert sqlite_drive_sync.cmd_restore(drive_db, local_db) == 0
    assert local_db.parent.is_dir()
    assert not local_db.exists()

    # Populate local SQLite DB with WAL mode and test atomic backup
    local_db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(local_db) as conn:
        conn.execute('PRAGMA journal_mode=WAL;')
        conn.execute('CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL);')
        conn.execute("INSERT INTO projects (id, name) VALUES ('p1', 'Colab Demo');")
        conn.commit()

    assert sqlite_drive_sync.cmd_backup(local_db, drive_db) == 0
    assert drive_db.is_file() and drive_db.stat().st_size > 0

    # Restore into a fresh local path and verify data integrity
    restored_db = tmp_path / 'fresh_runtime' / 'autoclip.db'
    assert sqlite_drive_sync.cmd_restore(drive_db, restored_db) == 0
    with sqlite3.connect(restored_db) as conn:
        rows = conn.execute('SELECT id, name FROM projects').fetchall()
    assert rows == [('p1', 'Colab Demo')]


def test_colab_notebook_and_scripts_are_valid():
    nb_path = ROOT / 'colab' / 'AutoClip_Colab.ipynb'
    nb = json.loads(nb_path.read_text(encoding='utf-8'))
    assert nb['nbformat'] == 4
    assert nb['metadata']['accelerator'] == 'GPU'
    code_sources = '\n'.join(
        ''.join(cell.get('source', []))
        for cell in nb['cells']
        if cell.get('cell_type') == 'code'
    )
    assert 'drive.mount' in code_sources
    assert 'setup_colab.sh' in code_sources
    assert 'start_colab.sh' in code_sources
    assert 'sqlite_drive_sync.py' in code_sources
    assert 'github.com/ThanhPham99/autoclip-1.git' in code_sources
    assert 'NGROK_AUTHTOKEN = ""' in code_sources  # Never hardcode secrets or tokens
    assert 'shutil.which("nvidia-smi")' in code_sources  # Must not crash on CPU runtimes

    for script_name in ('setup_colab.sh', 'start_colab.sh'):
        script_path = ROOT / 'colab' / script_name
        assert script_path.is_file()
        subprocess.run(['bash', '-n', str(script_path)], check=True)