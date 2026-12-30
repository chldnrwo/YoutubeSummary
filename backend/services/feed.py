"""
구독 피드 — 사용자별 DB 캐시 (feed_cache, 마이그레이션 v6)

레거시: 세션 메모리에 30일치를 캐시하고 화면 기간(3/7/14/30일)으로 필터. 새로고침 시 전체 재조회(순차, 수십 초).
신규: Worker가 `refresh_feed` 작업으로 병렬 조회해 DB에 저장 → 화면은 캐시를 즉시 표시하고 갱신은 백그라운드.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

from backend.core.db import get_conn, transaction

MAX_FETCH_DAYS = 30          # 레거시와 동일
STALE_AFTER_S = 30 * 60      # 이보다 오래된 캐시는 화면 진입 시 자동 갱신 요청


def get_cached(db: Path, user_id: int) -> tuple[list[dict], float] | None:
    row = get_conn(db).execute("SELECT videos_json, fetched_at FROM feed_cache WHERE user_id = ?", (user_id,)).fetchone()
    return (json.loads(row[0]), row[1]) if row else None


def store(db: Path, user_id: int, videos: list[dict]) -> None:
    with transaction(db) as conn:
        conn.execute("INSERT INTO feed_cache (user_id, videos_json, fetched_at) VALUES (?, ?, ?) "
                     "ON CONFLICT(user_id) DO UPDATE SET videos_json = excluded.videos_json, fetched_at = excluded.fetched_at",
                     (user_id, json.dumps(videos, ensure_ascii=False), time.time()))


def filter_videos(videos: list[dict], days: int, hidden: set[str], now: datetime | None = None) -> list[dict]:
    """레거시와 동일: published_at(UTC) >= now-days, 숨김 제외, 순서 유지"""
    cutoff = (now or datetime.utcnow()) - timedelta(days=days)
    out = []
    for v in videos:
        try:
            pub = datetime.fromisoformat(v['published_at'].replace('Z', '+00:00')).replace(tzinfo=None)
        except (KeyError, ValueError, AttributeError):
            continue
        if pub >= cutoff and v['video_id'] not in hidden:
            out.append(v)
    return out


def analyzed_video_ids(db: Path, user_id: int) -> set[str]:
    return {r[0] for r in get_conn(db).execute("SELECT DISTINCT video_id FROM insights WHERE user_id = ?", (user_id,))}


def analyzed_insight_ids(db: Path, user_id: int) -> dict[str, int]:
    """사용자별 분석 완료 video_id → 가장 최근 insight id 매핑"""
    rows = get_conn(db).execute(
        "SELECT video_id, MAX(id) FROM insights WHERE user_id = ? GROUP BY video_id",
        (user_id,),
    )
    return {r[0]: r[1] for r in rows}
