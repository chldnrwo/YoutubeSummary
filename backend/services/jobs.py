"""
SQLite 영속 작업 큐 (ADR-012)

보장:
- 중복 제출 방지: dedupe_key에 '활성 상태(queued/running)' 부분 UNIQUE 인덱스 → 같은 키 재제출 시 기존 job 반환
  once=True면 완료된 작업까지 포함해 같은 키를 1회만 등록 (스케줄 작업용)
- 단일 실행: claim은 단일 UPDATE…RETURNING으로 원자적. 리스(lease_until)가 만료된 running만 재획득 가능
- 펜싱: 모든 상태 변경은 locked_by = 현재 워커 AND status='running' 조건 → 리스를 잃은 워커의 늦은 쓰기 무시
- 단계 체크포인트: steps_json에 단계별 산출물 저장 → 재시도 시 완료 단계(예: LLM 호출)를 건너뜀
- 재시도: 일시적 오류만, 지수 백오프, max_attempts 초과 시 error
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from backend.core.db import get_conn, transaction
from backend.core.migrations import register

ACTIVE = ("queued", "running")


def _m004_jobs(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT NOT NULL,
            user_id INTEGER,
            dedupe_key TEXT,
            payload_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'queued',
            attempts INTEGER NOT NULL DEFAULT 0,
            max_attempts INTEGER NOT NULL DEFAULT 3,
            steps_json TEXT NOT NULL DEFAULT '{}',
            progress TEXT,
            result_json TEXT,
            error TEXT,
            locked_by TEXT,
            lease_until REAL,
            run_after REAL NOT NULL DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            started_at TEXT,
            finished_at TEXT,
            updated_at REAL
        );
        CREATE UNIQUE INDEX IF NOT EXISTS ux_jobs_active_dedupe ON jobs(dedupe_key)
            WHERE dedupe_key IS NOT NULL AND status IN ('queued', 'running');
        CREATE INDEX IF NOT EXISTS idx_jobs_claim ON jobs(status, run_after, id);
        CREATE INDEX IF NOT EXISTS idx_jobs_user ON jobs(user_id, id);
        CREATE INDEX IF NOT EXISTS idx_jobs_dedupe ON jobs(dedupe_key);
    """)


register(4, "jobs queue", _m004_jobs)


def _job_dict(row) -> dict:
    d = dict(row)
    for k in ("payload_json", "steps_json", "result_json"):
        v = d.pop(k, None)
        d[k.replace("_json", "")] = json.loads(v) if v else ({} if k != "result_json" else None)
    return d


# ---------------------------------------------------------------- 제출
def enqueue(db: Path, type_: str, payload: dict, user_id: int | None = None, dedupe_key: str | None = None,
            max_attempts: int = 3, once: bool = False, run_after: float = 0.0) -> tuple[int, bool]:
    """(job_id, 새로 생성 여부)"""
    now = time.time()
    with transaction(db) as conn:
        if dedupe_key:
            cond = "" if once else "AND status IN ('queued','running')"
            row = conn.execute(f"SELECT id FROM jobs WHERE dedupe_key = ? {cond} ORDER BY id DESC LIMIT 1",
                               (dedupe_key,)).fetchone()
            if row:
                return row[0], False
        try:
            cur = conn.execute(
                "INSERT INTO jobs (type, user_id, dedupe_key, payload_json, max_attempts, run_after, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (type_, user_id, dedupe_key, json.dumps(payload, ensure_ascii=False), max_attempts, run_after, now))
            return cur.lastrowid, True
        except sqlite3.IntegrityError:
            row = conn.execute("SELECT id FROM jobs WHERE dedupe_key = ? AND status IN ('queued','running')",
                               (dedupe_key,)).fetchone()
            return row[0], False


# ---------------------------------------------------------------- 워커 측
def claim(db: Path, worker_id: str, lease_s: float = 60.0, types: list[str] | None = None) -> dict | None:
    now = time.time()
    type_filter = ""
    params: list = [worker_id, now + lease_s, now, now, now]
    if types:
        type_filter = f"AND type IN ({','.join('?' * len(types))})"
        params += types
    with transaction(db) as conn:
        # 리스 만료 + 시도 횟수 소진 → error 처리
        conn.execute("""UPDATE jobs SET status='error', error=COALESCE(error,'') || '[리스 만료: 최대 시도 초과]',
                        finished_at=CURRENT_TIMESTAMP, locked_by=NULL, updated_at=?
                        WHERE status='running' AND lease_until < ? AND attempts >= max_attempts""", (now, now))
        row = conn.execute(f"""
            UPDATE jobs SET status='running', attempts=attempts+1, locked_by=?, lease_until=?,
                   started_at=COALESCE(started_at, CURRENT_TIMESTAMP), updated_at=?
            WHERE id = (
                SELECT id FROM jobs
                WHERE ((status='queued' AND run_after <= ?) OR (status='running' AND lease_until < ?))
                {type_filter}
                ORDER BY id LIMIT 1)
            RETURNING *""", params).fetchone()
        return _job_dict(row) if row else None


def heartbeat(db: Path, job_id: int, worker_id: str, lease_s: float = 60.0) -> bool:
    now = time.time()
    with transaction(db) as conn:
        cur = conn.execute("UPDATE jobs SET lease_until=?, updated_at=? WHERE id=? AND locked_by=? AND status='running'",
                           (now + lease_s, now, job_id, worker_id))
        return cur.rowcount == 1


class LeaseLost(Exception):
    """다른 워커가 작업을 가져감 → 현재 워커는 즉시 중단"""


def checkpoint_in(conn: sqlite3.Connection, job_id: int, worker_id: str, patch: dict,
                  progress: str | None = None, drop: tuple[str, ...] = ()) -> None:
    """외부 트랜잭션 안에서 단계 산출물 병합 (DB 쓰기와 원자적으로 커밋).
    drop: 더 필요 없는 큰 산출물(예: 자막 전문)을 같은 트랜잭션에서 제거 (L5)"""
    row = conn.execute("SELECT steps_json FROM jobs WHERE id=? AND locked_by=? AND status='running'",
                       (job_id, worker_id)).fetchone()
    if not row:
        raise LeaseLost(job_id)
    steps = json.loads(row[0] or "{}")
    steps.update(patch)
    for k in drop:
        steps.pop(k, None)
    conn.execute("UPDATE jobs SET steps_json=?, progress=COALESCE(?, progress), updated_at=? WHERE id=?",
                 (json.dumps(steps, ensure_ascii=False), progress, time.time(), job_id))


def checkpoint(db: Path, job_id: int, worker_id: str, patch: dict, progress: str | None = None,
               drop: tuple[str, ...] = ()) -> None:
    with transaction(db) as conn:
        checkpoint_in(conn, job_id, worker_id, patch, progress, drop)


def set_progress(db: Path, job_id: int, worker_id: str, progress: str) -> None:
    with transaction(db) as conn:
        conn.execute("UPDATE jobs SET progress=?, updated_at=? WHERE id=? AND locked_by=? AND status='running'",
                     (progress, time.time(), job_id, worker_id))


def complete(db: Path, job_id: int, worker_id: str, result: dict | None = None) -> bool:
    with transaction(db) as conn:
        cur = conn.execute("""UPDATE jobs SET status='done', result_json=?, error=NULL, locked_by=NULL, lease_until=NULL,
                              steps_json='{}', finished_at=CURRENT_TIMESTAMP, updated_at=? WHERE id=? AND locked_by=? AND status='running'""",
                           (json.dumps(result or {}, ensure_ascii=False), time.time(), job_id, worker_id))
        return cur.rowcount == 1


def fail(db: Path, job_id: int, worker_id: str, error: str, retryable: bool, base_backoff_s: float = 5.0) -> str:
    """재시도 가능하고 시도가 남았으면 queued(백오프), 아니면 error. 최종 상태 반환."""
    now = time.time()
    with transaction(db) as conn:
        row = conn.execute("SELECT attempts, max_attempts FROM jobs WHERE id=? AND locked_by=? AND status='running'",
                           (job_id, worker_id)).fetchone()
        if not row:
            return "lost"
        attempts, max_attempts = row
        if retryable and attempts < max_attempts:
            delay = base_backoff_s * (2 ** (attempts - 1))
            conn.execute("""UPDATE jobs SET status='queued', error=?, locked_by=NULL, lease_until=NULL, run_after=?,
                            updated_at=? WHERE id=?""", (error[:2000], now + delay, now, job_id))
            return "queued"
        # 최종 실패: 자막·분석 본문 같은 큰 산출물은 보존하지 않음 (L5)
        conn.execute("""UPDATE jobs SET status='error', error=?, locked_by=NULL, lease_until=NULL, steps_json='{}',
                        finished_at=CURRENT_TIMESTAMP, updated_at=? WHERE id=?""", (error[:2000], now, job_id))
        return "error"


def release(db: Path, worker_prefix: str) -> int:
    """정상 종료 시 아직 실행 중인 이 Worker의 작업을 즉시 대기열로 돌려놓음.
    중단된 시도는 횟수에 포함하지 않으며(attempts-1), 체크포인트부터 다른 Worker가 이어받음. 펜싱으로 늦은 쓰기는 무시됨."""
    now = time.time()
    with transaction(db) as conn:
        cur = conn.execute("""UPDATE jobs SET status='queued', locked_by=NULL, lease_until=NULL, run_after=0,
                              attempts=MAX(attempts-1, 0), updated_at=?
                              WHERE status='running' AND substr(locked_by, 1, ?) = ?""",
                           (now, len(worker_prefix), worker_prefix))
        return cur.rowcount


def purge(db: Path, done_days: int = 30, error_days: int = 90) -> int:
    """작업 기록 보존 정책 (L5): 완료·취소 30일, 실패 90일 지난 행 삭제.
    once 중복 방지 키(stocks:<날짜>)는 당일만 의미가 있으므로 이 기간이면 충분."""
    with transaction(db) as conn:
        cur = conn.execute("""DELETE FROM jobs WHERE
            (status IN ('done','cancelled') AND finished_at < datetime('now', ?)) OR
            (status = 'error' AND finished_at < datetime('now', ?))""", (f"-{done_days} days", f"-{error_days} days"))
        return cur.rowcount


# ---------------------------------------------------------------- 조회 (사용자 범위)
PUBLIC_COLS = "id, type, user_id, dedupe_key, payload_json, status, attempts, max_attempts, progress, result_json, error, created_at, started_at, finished_at, updated_at, '{}' AS steps_json"


def get_job(db: Path, user_id: int, job_id: int) -> dict | None:
    row = get_conn(db).execute(f"SELECT {PUBLIC_COLS} FROM jobs WHERE id=? AND user_id=?", (job_id, user_id)).fetchone()
    return _job_dict(row) if row else None


def list_jobs(db: Path, user_id: int, active_only: bool = False, limit: int = 50, since: float | None = None) -> list[dict]:
    sql = f"SELECT {PUBLIC_COLS} FROM jobs WHERE user_id=?"
    params: list = [user_id]
    if active_only:
        sql += " AND status IN ('queued','running')"
    if since is not None:
        sql += " AND updated_at > ?"
        params.append(since)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    return [_job_dict(r) for r in get_conn(db).execute(sql, params)]


def latest_job(db: Path, user_id: int, job_type: str) -> dict | None:
    """사용자의 해당 유형 최신 작업 1건 (자동 재등록 여부 판단용)"""
    row = get_conn(db).execute(
        f"SELECT {PUBLIC_COLS} FROM jobs WHERE user_id=? AND type=? ORDER BY id DESC LIMIT 1", (user_id, job_type)
    ).fetchone()
    return _job_dict(row) if row else None


def active_video_status(db: Path, user_id: int) -> dict[str, str]:
    """구독 피드 카드 상태용: video_id → queued/running/error (최근 작업 기준)"""
    rows = get_conn(db).execute("""
        SELECT json_extract(payload_json,'$.video_id') AS vid, status FROM jobs
        WHERE user_id=? AND type='analyze_video' AND id IN (
            SELECT MAX(id) FROM jobs WHERE user_id=? AND type='analyze_video'
            GROUP BY json_extract(payload_json,'$.video_id'))""", (user_id, user_id))
    return {r[0]: r[1] for r in rows if r[0]}


def cancel(db: Path, user_id: int, job_id: int) -> bool:
    with transaction(db) as conn:
        cur = conn.execute("""UPDATE jobs SET status='cancelled', finished_at=CURRENT_TIMESTAMP, updated_at=?
                              WHERE id=? AND user_id=? AND status='queued'""", (time.time(), job_id, user_id))
        return cur.rowcount == 1
