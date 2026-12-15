"""
위키 조회·관리 — 사용자 범위 제한 래퍼

wiki.py의 조회 함수(get_wiki_entities, get_entity_detail, get_claims_for_entity, get_all_claims,
get_extraction_stats, merge_entities)를 그대로 사용하되, entity_id만 받는 함수는 소유권을 먼저 확인합니다.

레거시가 사용자 범위 없이 조회하던 2곳은 신규에서 범위를 제한합니다(ADR-015):
- 주장 탭 채널 목록: wiki_claims 전체 DISTINCT → 내 인사이트의 주장만
- 채널 요약의 논조 분포·최근 주장: 같은 이름 채널의 모든 사용자 주장 → 내 인사이트의 주장만
  (단일 사용자 데이터에서는 삭제된 인사이트의 고아 주장을 제외하는 것 외에 결과가 같음)
"""
from __future__ import annotations

from pathlib import Path

from backend.core.db import get_conn, rows_to_dicts

PERIODS = {"1d": 1, "3d": 3, "7d": 7, "30d": 30, "90d": 90}
ENTITY_TYPES = ("COMPANY", "PERSON", "TOPIC")
SENTIMENTS = ("BULLISH", "BEARISH", "NEUTRAL")


def owns_entity(db: Path, user_id: int, entity_id: int) -> bool:
    return get_conn(db).execute("SELECT 1 FROM wiki_entities WHERE id = ? AND user_id = ?",
                                (entity_id, user_id)).fetchone() is not None


def entities(db: Path, user_id: int, entity_type: str | None, search: str | None, period: str | None,
             limit: int = 100) -> list[dict]:
    import wiki

    return wiki.get_wiki_entities(str(db), user_id, entity_type=entity_type if entity_type in ENTITY_TYPES else None,
                                  search=search or None, days=PERIODS.get(period or ""), limit=limit)


def entity_detail(db: Path, user_id: int, entity_id: int, claims_limit: int = 500) -> dict | None:
    import wiki

    if not owns_entity(db, user_id, entity_id):
        return None
    detail = wiki.get_entity_detail(str(db), entity_id)
    if detail is None:
        return None
    detail["claims"] = wiki.get_claims_for_entity(str(db), entity_id, limit=claims_limit)
    return detail


def claims(db: Path, user_id: int, channel: str | None, period: str | None, sentiment: str | None,
           limit: int = 100) -> list[dict]:
    """레거시 주장 탭: get_all_claims(limit 기본 100) 후 논조 필터를 화면에서 적용"""
    import wiki

    rows = wiki.get_all_claims(str(db), user_id, channel=channel or None, days=PERIODS.get(period or ""), limit=limit)
    if sentiment in SENTIMENTS:
        rows = [c for c in rows if c["sentiment"] == sentiment]
    return rows


def claim_channels(db: Path, user_id: int) -> list[str]:
    return [r[0] for r in get_conn(db).execute("""
        SELECT DISTINCT c.channel_title FROM wiki_claims c JOIN insights i ON i.id = c.insight_id
        WHERE i.user_id = ? AND c.channel_title IS NOT NULL ORDER BY c.channel_title""", (user_id,))]


def channel_summary(db: Path, user_id: int) -> list[dict]:
    """wiki.get_channel_summary와 같은 구조·정렬. 채널별 N+1 대신 4개 쿼리로 묶고, 주장은 사용자 범위로 제한."""
    conn = get_conn(db)
    channels = rows_to_dicts(conn.execute("""
        SELECT channel_title, COUNT(*) as insight_count FROM insights
        WHERE user_id = ? AND channel_title IS NOT NULL
        GROUP BY channel_title ORDER BY insight_count DESC, channel_title""", (user_id,)))
    topics: dict[str, list] = {}
    for r in conn.execute("""
        SELECT channel_title, name, cnt FROM (
            SELECT i.channel_title, e.name, COUNT(*) AS cnt,
                   ROW_NUMBER() OVER (PARTITION BY i.channel_title ORDER BY COUNT(*) DESC, e.id) AS rn
            FROM wiki_insight_entities wie
            JOIN wiki_entities e ON wie.entity_id = e.id
            JOIN insights i ON wie.insight_id = i.id
            WHERE i.user_id = ? AND i.channel_title IS NOT NULL AND i.published_at >= date('now', '-30 days')
            GROUP BY i.channel_title, e.id)
        WHERE rn <= 5 ORDER BY channel_title, rn""", (user_id,)):
        topics.setdefault(r[0], []).append({"name": r[1], "cnt": r[2]})
    sentiments: dict[str, dict] = {}
    for r in conn.execute("""
        SELECT c.channel_title, c.sentiment, COUNT(*) FROM wiki_claims c JOIN insights i ON i.id = c.insight_id
        WHERE i.user_id = ? GROUP BY c.channel_title, c.sentiment""", (user_id,)):
        sentiments.setdefault(r[0], {})[r[1]] = r[2]
    recent: dict[str, list] = {}
    for r in conn.execute("""
        SELECT channel_title, claim_text, claim_type, sentiment, source_date FROM (
            SELECT c.*, ROW_NUMBER() OVER (PARTITION BY c.channel_title ORDER BY c.source_date DESC, c.id) AS rn
            FROM wiki_claims c JOIN insights i ON i.id = c.insight_id WHERE i.user_id = ?)
        WHERE rn <= 5 ORDER BY channel_title, rn""", (user_id,)):
        recent.setdefault(r[0], []).append({"claim_text": r[1], "claim_type": r[2], "sentiment": r[3], "source_date": r[4]})
    for ch in channels:
        name = ch["channel_title"]
        ch["recent_topics"] = topics.get(name, [])
        ch["sentiment_distribution"] = sentiments.get(name, {})
        ch["recent_claims"] = recent.get(name, [])
    return channels


def stats(db: Path, user_id: int) -> dict:
    import wiki

    return wiki.get_extraction_stats(str(db), user_id)


def failed_insight_ids(db: Path, user_id: int) -> list[int]:
    return [r[0] for r in get_conn(db).execute(
        "SELECT id FROM insights WHERE user_id = ? AND wiki_extracted = -1", (user_id,))]


def merge(db: Path, user_id: int, keep_id: int, remove_id: int) -> bool:
    import wiki

    if keep_id == remove_id or not (owns_entity(db, user_id, keep_id) and owns_entity(db, user_id, remove_id)):
        return False
    wiki.merge_entities(str(db), keep_id, remove_id)
    return True
