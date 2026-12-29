"""
분석 결과(insights)·사용자·읽음·숨김 저장소 — 모든 함수는 세션 사용자(user_id) 범위로 제한

레거시 app.py의 동일 기능과 결과가 같아야 합니다 (backend/tests/test_step2_services.py).
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from backend.core.db import get_conn, rows_to_dicts, transaction
from backend.services.display import normalize_for_detail, summary_block

KST = timezone(timedelta(hours=9))
LIST_COLUMNS = "id, video_id, video_url, title, created_at, published_at, category, channel_title"


# ------------------------------------------------------------------ 사용자
def upsert_user(db: Path, channel_id: str, name: str | None = None, profile_image: str | None = None) -> int:
    """
    레거시 upsert_user와 동일하되, user_id NULL 데이터 귀속은 '최초 사용자'일 때만 수행 (ADR-009).
    레거시는 모든 신규 사용자에게 귀속을 시도해, 스케줄러가 만든 NULL 종목과 UNIQUE 충돌로 로그인이 실패했음.
    """
    with transaction(db) as conn:
        row = conn.execute("SELECT id FROM users WHERE channel_id = ?", (channel_id,)).fetchone()
        if row:
            user_id = row[0]
            if name or profile_image:
                conn.execute(
                    "UPDATE users SET name = COALESCE(?, name), profile_image = COALESCE(?, profile_image) WHERE id = ?",
                    (name, profile_image, user_id))
            return user_id
        is_first_user = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
        cur = conn.execute("INSERT INTO users (channel_id, name, profile_image) VALUES (?, ?, ?)",
                           (channel_id, name, profile_image))
        user_id = cur.lastrowid
        if not is_first_user:
            return user_id
        conn.execute("UPDATE insights SET user_id = ? WHERE user_id IS NULL", (user_id,))
        # 중복 NULL 종목은 UNIQUE(symbol,user_id,stock_type) 충돌 → 첫 행만 귀속, 나머지는 그대로 둠
        conn.execute("UPDATE OR IGNORE stocks SET user_id = ? WHERE user_id IS NULL", (user_id,))
        conn.execute("UPDATE hidden_videos SET user_id = ? WHERE user_id IS NULL", (user_id,))
        return user_id


def get_user(db: Path, user_id: int) -> dict | None:
    row = get_conn(db).execute("SELECT id, channel_id, name, profile_image FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


# ------------------------------------------------------------------ 목록·상세
def list_insights(db: Path, user_id: int, limit: int | None = None, cursor: tuple[str, int] | None = None,
                  q: str | None = None, category: str | None = None) -> list[dict]:
    """
    최신순 목록 (본문 제외). 커버링 인덱스 idx_insights_meta 사용.
    cursor=(created_at, id): 해당 항목 다음부터 (키셋 페이지네이션)
    """
    sql = f"SELECT {LIST_COLUMNS} FROM insights WHERE user_id = ?"
    params: list = [user_id]
    if cursor:
        sql += " AND (created_at < ? OR (created_at = ? AND id < ?))"
        params += [cursor[0], cursor[0], cursor[1]]
    if q:
        sql += " AND title LIKE ?"
        params.append(f"%{q}%")
    if category:
        sql += " AND category = ?"
        params.append(category)
    sql += " ORDER BY created_at DESC, id DESC"
    if limit:
        sql += " LIMIT ?"
        params.append(limit)
    return rows_to_dicts(get_conn(db).execute(sql, params))


def list_page(db: Path, user_id: int, limit: int = 50, cursor: tuple[str, int] | None = None,
              since: str | None = None, until: str | None = None, q: str | None = None,
              category: str | None = None) -> tuple[list[dict], tuple[str, int] | None]:
    """
    사이드바·목록용 페이지: 최신순, 키셋 커서, 생성 시각 구간 [since, until), 읽음 여부 포함.
    구간 경계는 bucket_counts의 since_today/since_week와 같은 값을 사용 (레거시 오늘/금주/과거 그룹).
    """
    sql = f"""SELECT {LIST_COLUMNS},
                     EXISTS(SELECT 1 FROM read_insights r WHERE r.user_id = insights.user_id AND r.insight_id = insights.id) AS is_read
              FROM insights WHERE user_id = ?"""
    params: list = [user_id]
    if since:
        sql += " AND substr(created_at,1,19) >= ?"
        params.append(since)
    if until:
        sql += " AND substr(created_at,1,19) < ?"
        params.append(until)
    if cursor:
        sql += " AND (created_at < ? OR (created_at = ? AND id < ?))"
        params += [cursor[0], cursor[0], cursor[1]]
    if q:
        sql += " AND title LIKE ?"
        params.append(f"%{q}%")
    if category:
        sql += " AND category = ?"
        params.append(category)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(limit + 1)
    rows = rows_to_dicts(get_conn(db).execute(sql, params))
    for r in rows:
        r["is_read"] = bool(r["is_read"])
    nxt = (rows[limit - 1]["created_at"], rows[limit - 1]["id"]) if len(rows) > limit else None
    return rows[:limit], nxt


def bucket_counts(db: Path, user_id: int, now: datetime | None = None) -> dict:
    """사이드바 그룹(오늘/이번주/과거) 건수 — 레거시와 같은 UTC 기준·경계"""
    now = now or datetime.utcnow()
    d1 = (now - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    d7 = (now - timedelta(hours=168)).strftime("%Y-%m-%d %H:%M:%S")
    row = get_conn(db).execute("""
        SELECT SUM(CASE WHEN substr(created_at,1,19) >= ? THEN 1 ELSE 0 END),
               SUM(CASE WHEN substr(created_at,1,19) < ? AND substr(created_at,1,19) >= ? THEN 1 ELSE 0 END),
               SUM(CASE WHEN substr(created_at,1,19) < ? THEN 1 ELSE 0 END)
        FROM insights WHERE user_id = ?""", (d1, d1, d7, d7, user_id)).fetchone()
    return {"today": row[0] or 0, "week": row[1] or 0, "past": row[2] or 0, "since_today": d1, "since_week": d7}


def get_insight(db: Path, user_id: int, insight_id: int, include_transcript: bool = False) -> dict | None:
    cols = "*" if include_transcript else \
        "id, video_id, video_url, title, analysis_result, created_at, user_id, published_at, category, channel_title, model_name, wiki_extracted, media_meta_json"
    row = get_conn(db).execute(f"SELECT {cols} FROM insights WHERE id = ? AND user_id = ?",
                               (insight_id, user_id)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["display_title"], d["display_analysis"] = normalize_for_detail(d.get("title"), d["analysis_result"])
    return d


def existing_insight_id(db: Path, user_id: int, video_id: str) -> int | None:
    """이 사용자가 이미 분석한 영상이면 가장 최근 분석 id (중복 제출 방지, L7)"""
    row = get_conn(db).execute("SELECT id FROM insights WHERE user_id = ? AND video_id = ? ORDER BY id DESC LIMIT 1",
                               (user_id, video_id)).fetchone()
    return row[0] if row else None


def delete_insight(db: Path, user_id: int, insight_id: int) -> dict | None:
    """
    레거시와 동일하게 insights·read_insights를 삭제하고, 추가로 FTS 색인 항목도 제거합니다(ADR-009).
    Chroma 문서 삭제는 반환값(video_id)으로 호출부가 처리합니다.
    """
    with transaction(db) as conn:
        row = conn.execute("SELECT id, video_id, title, analysis_result, transcript FROM insights WHERE id = ? AND user_id = ?",
                           (insight_id, user_id)).fetchone()
        if not row:
            return None
        try:
            conn.execute("INSERT INTO insights_fts(insights_fts, rowid, title, analysis_result, transcript) VALUES('delete', ?, ?, ?, ?)",
                         (row["id"], row["title"], row["analysis_result"], row["transcript"]))
        except sqlite3.DatabaseError:
            pass  # FTS 미색인 항목
        conn.execute("DELETE FROM read_insights WHERE insight_id = ?", (insight_id,))
        conn.execute("DELETE FROM insights WHERE id = ?", (insight_id,))
        return {"id": row["id"], "video_id": row["video_id"]}


# ------------------------------------------------------------------ 읽음
def read_ids(db: Path, user_id: int) -> set[int]:
    return {r[0] for r in get_conn(db).execute("SELECT insight_id FROM read_insights WHERE user_id = ?", (user_id,))}


def mark_read(db: Path, user_id: int, insight_id: int) -> bool:
    with transaction(db) as conn:
        if not conn.execute("SELECT 1 FROM insights WHERE id = ? AND user_id = ?", (insight_id, user_id)).fetchone():
            return False
        conn.execute("INSERT OR IGNORE INTO read_insights (user_id, insight_id) VALUES (?, ?)", (user_id, insight_id))
        return True


def mark_all_read(db: Path, user_id: int) -> None:
    with transaction(db) as conn:
        conn.execute("INSERT OR IGNORE INTO read_insights (user_id, insight_id) SELECT ?, id FROM insights WHERE user_id = ?",
                     (user_id, user_id))


# ------------------------------------------------------------------ 숨김
def hidden_ids(db: Path, user_id: int) -> set[str]:
    return {r[0] for r in get_conn(db).execute("SELECT video_id FROM hidden_videos WHERE user_id = ?", (user_id,))}


def hide_video(db: Path, user_id: int, video_id: str) -> None:
    with transaction(db) as conn:
        conn.execute("INSERT OR IGNORE INTO hidden_videos (video_id, user_id) VALUES (?, ?)", (video_id, user_id))


def unhide_video(db: Path, user_id: int, video_id: str) -> None:
    with transaction(db) as conn:
        conn.execute("DELETE FROM hidden_videos WHERE video_id = ? AND user_id = ?", (video_id, user_id))


# ------------------------------------------------------------------ 요약 데이터 화면
def _parse_date(val: date | str) -> date:
    return val if isinstance(val, date) and not isinstance(val, datetime) else date.fromisoformat(str(val))


def summary_data(db: Path, user_id: int, days: int | None = 3, channels: list[str] | None = None,
                 now: datetime | None = None, source: str = "all",
                 start_date: date | str | None = None, end_date: date | str | None = None) -> dict:
    """레거시 '요약 데이터' 화면과 동일한 필터·포맷.
    - start_date/end_date가 주어지면 KST 달력일 [start_date 00:00:00, end_date 23:59:59]를 UTC로 환산해 created_at을 필터링
    - 그렇지 않으면 기존대로 created_at UTC 기준 최근 N일(days) 필터링
    source: 'youtube'(ig: 제외) | 'instagram'(ig:만) | 'all'(레거시 동작, 기본)"""
    src_sql = {"youtube": " AND video_id NOT LIKE 'ig:%'", "instagram": " AND video_id LIKE 'ig:%'"}.get(source, "")
    if start_date is not None or end_date is not None:
        if start_date is None or end_date is None:
            raise ValueError("시작일과 종료일을 모두 입력해 주세요.")
        sd, ed = _parse_date(start_date), _parse_date(end_date)
        if sd > ed:
            raise ValueError("시작일이 종료일보다 늦습니다.")
        # KST 달력일 [sd 00:00:00, ed+1일 00:00:00) → UTC 문자열 경계로 변환
        start_utc = datetime(sd.year, sd.month, sd.day, tzinfo=KST).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        end_utc_excl = (datetime(ed.year, ed.month, ed.day, tzinfo=KST) + timedelta(days=1)).astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        rows = rows_to_dicts(get_conn(db).execute(f"""
            SELECT id, video_id, title, analysis_result, created_at, published_at, channel_title
            FROM insights WHERE user_id = ? AND substr(created_at,1,19) >= ? AND substr(created_at,1,19) < ?{src_sql}
            ORDER BY created_at DESC, id DESC""", (user_id, start_utc, end_utc_excl)))
    else:
        now = now or datetime.utcnow()
        cutoff = (now - timedelta(days=days if days is not None else 3)).strftime("%Y-%m-%d %H:%M:%S")
        rows = rows_to_dicts(get_conn(db).execute(f"""
            SELECT id, video_id, title, analysis_result, created_at, published_at, channel_title
            FROM insights WHERE user_id = ? AND substr(created_at,1,19) >= ?{src_sql}
            ORDER BY created_at DESC, id DESC""", (user_id, cutoff)))
    all_channels = sorted({r["channel_title"] for r in rows if r["channel_title"]})
    if channels:
        rows = [r for r in rows if r["channel_title"] in channels]
    items = []
    for idx, r in enumerate(rows):
        items.append({"id": r["id"], "title": r["title"], "channel_title": r["channel_title"],
                      "published_at": r["published_at"],
                      "text": summary_block(idx, r["title"], r["video_id"], r["channel_title"], r["published_at"], r["analysis_result"])})
    return {"channels": all_channels, "items": items, "full_text": "\n\n\n".join(i["text"] for i in items)}


def insights_for_newspaper(db: Path, user_id: int, start: str, end: str) -> list[dict]:
    """신문 발행 대상: published_at(날짜)이 [start, end]인 항목 (레거시 동일, 최신 저장순)"""
    rows = rows_to_dicts(get_conn(db).execute("""
        SELECT id, title, analysis_result, published_at, category FROM insights
        WHERE user_id = ? AND published_at IS NOT NULL AND published_at != '' AND video_id NOT LIKE 'ig:%'
        ORDER BY created_at DESC""", (user_id,)))
    out = []
    for r in rows:
        try:
            d = datetime.fromisoformat(r["published_at"].replace('Z', '+00:00')).replace(tzinfo=None).date().isoformat()
        except ValueError:
            continue
        if start <= d <= end:
            out.append(r)
    return out
