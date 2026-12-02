#!/usr/bin/env python3
"""Atomic SQLite synchronization helper between local Colab disk and Google Drive FUSE.

Running SQLite directly on Google Drive FUSE causes lock contention and slow journal
flushes when uvicorn and Celery write concurrently. This utility keeps the active DB on
local SSD (`/content/runtime/autoclip.db`) and performs atomic online backups back to
Google Drive on change and graceful shutdown.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import signal
import sqlite3
import sys
import tempfile
import time


def _snapshot_state(db_path: Path) -> tuple[int, int, int, int]:
    """Return `(mtime_ns, size, wal_mtime_ns, wal_size)` for change detection."""
    st = db_path.stat() if db_path.is_file() else None
    wal = db_path.with_name(db_path.name + '-wal')
    wal_st = wal.stat() if wal.is_file() else None
    return (
        st.st_mtime_ns if st else 0,
        st.st_size if st else 0,
        wal_st.st_mtime_ns if wal_st else 0,
        wal_st.st_size if wal_st else 0,
    )


def copy_sqlite_atomic(src: Path, dst: Path) -> bool:
    """Online-backup `src` SQLite DB atomically into `dst`. Returns True if copied."""
    if not src.is_file() or src.stat().st_size == 0:
        return False

    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f'.{dst.name}.', suffix='.tmp', dir=str(dst.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        src_uri = f'file:{src.as_posix()}?mode=ro'
        with sqlite3.connect(src_uri, uri=True, timeout=15.0) as src_conn:
            with sqlite3.connect(str(tmp_path), timeout=15.0) as dst_conn:
                src_conn.backup(dst_conn)
        os.replace(tmp_path, dst)
        return True
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def cmd_restore(drive_db: Path, local_db: Path) -> int:
    if not drive_db.is_file() or drive_db.stat().st_size == 0:
        local_db.parent.mkdir(parents=True, exist_ok=True)
        print(f'[sqlite-sync] No existing Drive DB at {drive_db}; starting fresh.', flush=True)
        return 0
    copy_sqlite_atomic(drive_db, local_db)
    print(f'[sqlite-sync] Restored DB {drive_db} -> {local_db}', flush=True)
    return 0


def cmd_backup(local_db: Path, drive_db: Path) -> int:
    if copy_sqlite_atomic(local_db, drive_db):
        print(f'[sqlite-sync] Synced DB {local_db} -> {drive_db}', flush=True)
    return 0


def cmd_watch(local_db: Path, drive_db: Path, interval: int) -> int:
    stop = False

    def _handle_sig(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)

    last_state: tuple[int, int, int, int] | None = _snapshot_state(local_db) if local_db.is_file() else None
    interval = max(5, int(interval))

    while not stop:
        for _ in range(interval):
            if stop:
                break
            time.sleep(1)
        if stop:
            break
        if not local_db.is_file():
            continue
        cur_state = _snapshot_state(local_db)
        if cur_state != last_state:
            try:
                if copy_sqlite_atomic(local_db, drive_db):
                    last_state = cur_state
                    print(f'[sqlite-sync] Synced DB update -> {drive_db}', flush=True)
            except Exception as exc:  # noqa: BLE001
                print(f'[sqlite-sync] Warning: sync attempt failed ({type(exc).__name__}: {exc})', file=sys.stderr, flush=True)

    if local_db.is_file():
        try:
            copy_sqlite_atomic(local_db, drive_db)
            print(f'[sqlite-sync] Final DB sync complete -> {drive_db}', flush=True)
        except Exception as exc:  # noqa: BLE001
            print(f'[sqlite-sync] Warning: final sync failed ({type(exc).__name__}: {exc})', file=sys.stderr, flush=True)
            return 1
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description='Atomic SQLite sync for AutoClip on Google Colab.')
    sub = parser.add_subparsers(dest='command', required=True)

    p_restore = sub.add_parser('restore', help='Restore SQLite DB from Google Drive to local runtime path.')
    p_restore.add_argument('--drive-db', required=True, type=Path)
    p_restore.add_argument('--local-db', required=True, type=Path)

    p_backup = sub.add_parser('backup', help='Back up local runtime SQLite DB atomically to Google Drive.')
    p_backup.add_argument('--local-db', required=True, type=Path)
    p_backup.add_argument('--drive-db', required=True, type=Path)

    p_watch = sub.add_parser('watch', help='Periodically back up local runtime SQLite DB when modified.')
    p_watch.add_argument('--local-db', required=True, type=Path)
    p_watch.add_argument('--drive-db', required=True, type=Path)
    p_watch.add_argument('--interval', type=int, default=20)

    args = parser.parse_args()
    if args.command == 'restore':
        return cmd_restore(args.drive_db, args.local_db)
    if args.command == 'backup':
        return cmd_backup(args.local_db, args.drive_db)
    return cmd_watch(args.local_db, args.drive_db, args.interval)


if __name__ == '__main__':
    raise SystemExit(main())
