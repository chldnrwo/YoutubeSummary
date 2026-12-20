"""
스키마 마이그레이션 (추가만 허용 — 기존 테이블·컬럼 삭제/변경 금지)

프로세스 시작 시 1회 `migrate(db_path)`를 호출합니다. 적용 이력은 schema_migrations 테이블에 기록됩니다.
레거시 Streamlit 앱과 같은 DB를 공유해도 안전합니다 (신규 인덱스·테이블만 추가).

실행: python -m backend.core.migrations [db_path]
"""
from __future__ import annotations

import os
import sqlite3
import sys
import time
from pathlib import Path
from typing import Callable

from backend.core.db import connect

BASELINE_SQL = Path(__file__).with_name("schema_baseline.sql")


def _m001_baseline(conn: sqlite3.Connection) -> None:
    """운영 스키마 기준선 (신규 DB에서만 실제로 생성됨)"""
    conn.executescript(BASELINE_SQL.read_text(encoding="utf-8"))


def _m002_read_indexes(conn: sqlite3.Connection) -> None:
    """
    조회 성능 인덱스 (BENCHMARK.md Step 1 참고)
    insights 행은 자막(transcript)이 커서 overflow 페이지를 가지므로,
    목록·조인에 필요한 메타데이터만 담은 커버링 인덱스로 본문 접근을 피합니다.
    """
    stmts = [
        # 사이드바·목록: WHERE user_id ORDER BY created_at (커버링)
        "CREATE INDEX IF NOT EXISTS idx_insights_meta ON insights(user_id, created_at, id, video_id, video_url, title, published_at, category, channel_title)",
        # 조인 시 id → published_at (커버링). 플래너는 좁은 인덱스만 rowid 조회 대신 선택함
        "CREATE INDEX IF NOT EXISTS idx_insights_id_pub ON insights(id, published_at)",
        # 위키 채널 요약
        "CREATE INDEX IF NOT EXISTS idx_insights_user_channel_pub ON insights(user_id, channel_title, published_at)",
        "CREATE INDEX IF NOT EXISTS idx_claims_channel_date ON wiki_claims(channel_title, source_date)",
        "CREATE INDEX IF NOT EXISTS idx_claims_channel_sent ON wiki_claims(channel_title, sentiment)",
        "CREATE INDEX IF NOT EXISTS idx_claims_insight ON wiki_claims(insight_id)",
        "CREATE INDEX IF NOT EXISTS idx_wiki_entities_user ON wiki_entities(user_id, entity_type)",
        "CREATE INDEX IF NOT EXISTS idx_wce_entity ON wiki_claim_entities(entity_id)",
        # 기타 사용자 범위 조회
        "CREATE INDEX IF NOT EXISTS idx_rag_chat_session ON rag_chat_history(session_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_rag_sessions_user ON rag_sessions(user_id, updated_at)",
        "CREATE INDEX IF NOT EXISTS idx_hidden_user ON hidden_videos(user_id)",
        "CREATE INDEX IF NOT EXISTS idx_newspapers_user ON newspapers(user_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_stocks_user_type ON stocks(user_id, stock_type)",
    ]
    for s in stmts:
        conn.execute(s)


def _m003_analyze(conn: sqlite3.Connection) -> None:
    """플래너 통계 (커버링 인덱스 선택에 필요)"""
    conn.execute("ANALYZE")


def _m005_fts_rebuild(conn: sqlite3.Connection) -> None:
    """
    FTS5 외부 콘텐츠 색인을 콘텐츠 테이블 기준으로 재구축 (ADR-013)
    레거시는 재분석·삭제 시 FTS를 갱신하지 않아 색인이 어긋나 있음(운영 사본: 색인 3,722 / 행 3,736,
    'integrity-check' rank=1 실패). 이후 신규 서비스의 행 단위 'delete'가 안전하려면 정합 상태가 전제되어야 함.
    """
    for t in ("insights_fts", "claims_fts", "entities_fts"):
        conn.execute(f"INSERT INTO {t}({t}) VALUES('rebuild')")


def _m007_rag_citations(conn: sqlite3.Connection) -> None:
    """RAG 답변의 인용(근거)을 대화 기록과 함께 저장 — 화면을 떠나거나 새로고침해도 유실되지 않게 (L3). ADD COLUMN만."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(rag_chat_history)")}
    if "citations_json" not in cols:
        conn.execute("ALTER TABLE rag_chat_history ADD COLUMN citations_json TEXT")


def _m008_hidden_per_user(conn: sqlite3.Connection) -> None:
    """hidden_videos의 video_id 전역 UNIQUE → (video_id, user_id) 복합 UNIQUE (ADR-016 제약 해소).
    다른 사용자가 이미 숨긴 영상을 숨길 수 없던 문제를 해결. 행·id는 그대로 복사, 레거시 쿼리와 호환."""
    # executescript는 진행 중인 트랜잭션을 커밋해 버리므로 문장을 하나씩 실행 (한 트랜잭션으로 원자적 적용)
    for stmt in (
        """CREATE TABLE hidden_videos_v8 (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id TEXT NOT NULL,
            hidden_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            user_id INTEGER REFERENCES users(id))""",
        "INSERT INTO hidden_videos_v8 (id, video_id, hidden_at, user_id) SELECT id, video_id, hidden_at, user_id FROM hidden_videos",
        "DROP TABLE hidden_videos",
        "ALTER TABLE hidden_videos_v8 RENAME TO hidden_videos",
        "CREATE UNIQUE INDEX ux_hidden_video_user ON hidden_videos(video_id, user_id)",
        "CREATE INDEX IF NOT EXISTS idx_hidden_user ON hidden_videos(user_id)",
    ):
        conn.execute(stmt)


def _m009_media_meta(conn: sqlite3.Connection) -> None:
    """인스타 릴스 분석의 영상 길이·실제 토큰 등 메타데이터. ADD COLUMN만 (레거시 앱과 호환)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(insights)")}
    if "media_meta_json" not in cols:
        conn.execute("ALTER TABLE insights ADD COLUMN media_meta_json TEXT")


MIGRATIONS: list[tuple[int, str, Callable[[sqlite3.Connection], None]]] = [
    (1, "baseline schema", _m001_baseline),
    (2, "read indexes", _m002_read_indexes),
    (3, "analyze", _m003_analyze),
    (5, "fts rebuild", _m005_fts_rebuild),
    (7, "rag citations", _m007_rag_citations),
    (8, "hidden videos per user", _m008_hidden_per_user),
    (9, "insights media_meta_json", _m009_media_meta),
]


def applied_versions(conn: sqlite3.Connection) -> set[int]:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version INTEGER PRIMARY KEY,
            name TEXT NOT NULL,
            applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    return {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}


def register(version: int, name: str, fn: Callable[[sqlite3.Connection], None]) -> None:
    """다른 모듈(작업 큐 등)이 마이그레이션을 추가할 때 사용.
    같은 번호·같은 이름의 재등록(모듈 중복 import)은 무시하고, 같은 번호에 다른 이름이면 즉시 실패시킨다.
    (조용히 무시하면 두 기능이 번호를 나눠 쓸 때 한쪽 마이그레이션이 누락됨 — 번호 대역은 DECISIONS.md ADR-020)"""
    for v, n, _ in MIGRATIONS:
        if v == version:
            if n != name:
                raise ValueError(f"마이그레이션 v{version} 번호 충돌: 이미 '{n}'이(가) 사용 중입니다 (등록 시도: '{name}')")
            return
    MIGRATIONS.append((version, name, fn))
    MIGRATIONS.sort(key=lambda m: m[0])


def migrate(db_path: Path | str, verbose: bool = False) -> list[int]:
    """미적용 마이그레이션을 순서대로 적용하고 적용된 버전 목록을 반환합니다."""
    # 다른 모듈이 정의한 마이그레이션 등록 (import 시 register 호출)
    import backend.services.auth  # noqa: F401
    import backend.services.jobs  # noqa: F401
    import backend.market.store  # noqa: F401  (v20~: 자산관리 시세, ADR-020)

    conn = connect(db_path, row_factory=False)
    try:
        # API·Worker가 동시에 기동하면 한쪽이 마이그레이션(FTS 재구축 등, 수십 초)을 하는 동안
        # 다른 쪽은 기다려야 함 → 마이그레이션 연결만 대기 한도를 길게 (기본 10분)
        conn.execute(f"PRAGMA busy_timeout = {int(os.environ.get('MIGRATE_LOCK_TIMEOUT_MS', '600000'))}")
        # WAL은 DB 파일에 영구 기록됨 (레거시 앱과 호환)
        conn.execute("PRAGMA journal_mode = WAL")
        done = applied_versions(conn)
        newly = []
        for version, name, fn in MIGRATIONS:
            if version in done:
                continue
            t0 = time.perf_counter()
            conn.execute("BEGIN IMMEDIATE")
            # 쓰기 락을 얻은 뒤 다시 확인: 대기 중 다른 프로세스가 이미 적용했을 수 있음
            if conn.execute("SELECT 1 FROM schema_migrations WHERE version = ?", (version,)).fetchone():
                conn.rollback()
                continue
            try:
                fn(conn)
                conn.execute("INSERT INTO schema_migrations(version, name) VALUES (?, ?)", (version, name))
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            newly.append(version)
            if verbose:
                print(f"[MIGRATE] v{version} {name}: {(time.perf_counter() - t0) * 1000:.0f}ms")
        return newly
    finally:
        conn.close()


if __name__ == "__main__":
    from backend.core.config import get_settings

    target = Path(sys.argv[1]) if len(sys.argv) > 1 else get_settings().db_path
    print(f"[MIGRATE] 대상: {target}")
    print(f"[MIGRATE] 적용: {migrate(target, verbose=True)}")
