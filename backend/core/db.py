"""
SQLite 연결 관리

- 연결마다 busy_timeout·synchronous·foreign_keys 등 PRAGMA 적용
- WAL 모드는 DB 파일에 영구 저장되므로 마이그레이션 시 1회 설정 (migrations.py)
- 스레드별 연결 재사용 (FastAPI 스레드풀 / Worker 스레드에서 안전)

주의: foreign_keys는 레거시 앱이 끄고 사용해 왔으므로, 기존 동작과 동일하게 OFF를 유지합니다.
(ON으로 바꾸면 기존 데이터의 고아 레코드 때문에 삭제·삽입이 실패할 수 있음 — ADR-005)
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

BUSY_TIMEOUT_MS = 5000

_local = threading.local()


def _apply_pragmas(conn: sqlite3.Connection) -> None:
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA temp_store = MEMORY")
    conn.execute("PRAGMA cache_size = -20000")  # 약 20MB


def connect(db_path: Path | str, row_factory: bool = True) -> sqlite3.Connection:
    """새 연결을 생성합니다. (단발성 스크립트·테스트용)"""
    conn = sqlite3.connect(str(db_path), timeout=BUSY_TIMEOUT_MS / 1000, check_same_thread=False)
    _apply_pragmas(conn)
    if row_factory:
        conn.row_factory = sqlite3.Row
    return conn


def get_conn(db_path: Path | str) -> sqlite3.Connection:
    """현재 스레드의 재사용 연결을 반환합니다."""
    key = str(Path(db_path).resolve())
    pool: dict = getattr(_local, "pool", None) or {}
    _local.pool = pool
    conn = pool.get(key)
    if conn is None:
        conn = connect(key)
        pool[key] = conn
    return conn


def close_thread_connections() -> None:
    pool: dict = getattr(_local, "pool", None) or {}
    for conn in pool.values():
        try:
            conn.close()
        except Exception:
            pass
    _local.pool = {}


@contextmanager
def transaction(db_path: Path | str, immediate: bool = True) -> Iterator[sqlite3.Connection]:
    """쓰기 트랜잭션. 예외 발생 시 롤백합니다."""
    conn = get_conn(db_path)
    conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    else:
        conn.commit()


def rows_to_dicts(rows) -> list[dict]:
    return [dict(r) for r in rows]
