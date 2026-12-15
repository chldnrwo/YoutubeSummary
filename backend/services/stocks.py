"""
주식·컨센서스 저장소 (사용자 범위 제한)

조회 결과는 레거시 get_watched_stocks / get_groups / get_daily_prices / get_consensus_data /
get_all_consensus_summary와 동일합니다. 수집(네트워크)은 market_fetch_core(원본 보존)를 사용합니다.
"""
from __future__ import annotations

from pathlib import Path

from backend.core.db import get_conn, rows_to_dicts, transaction

CONSENSUS_ITEM = '영업이익(발표기준)'


# ------------------------------------------------------------------ 그룹
def list_groups(db: Path, user_id: int, group_type: str) -> list[dict]:
    return rows_to_dicts(get_conn(db).execute(
        "SELECT id, name FROM stock_groups WHERE user_id = ? AND group_type = ? ORDER BY created_at ASC",
        (user_id, group_type)))


def create_group(db: Path, user_id: int, name: str, group_type: str) -> int:
    with transaction(db) as conn:
        return conn.execute("INSERT INTO stock_groups (user_id, name, group_type) VALUES (?, ?, ?)",
                            (user_id, name, group_type)).lastrowid


def delete_group(db: Path, user_id: int, group_id: int) -> bool:
    with transaction(db) as conn:
        if not conn.execute("SELECT 1 FROM stock_groups WHERE id = ? AND user_id = ?", (group_id, user_id)).fetchone():
            return False
        conn.execute("UPDATE stocks SET group_id = NULL WHERE group_id = ? AND user_id = ?", (group_id, user_id))
        conn.execute("DELETE FROM stock_groups WHERE id = ?", (group_id,))
        return True


def owns_group(db: Path, user_id: int, group_id: int | None) -> bool:
    if group_id is None:
        return True
    return get_conn(db).execute("SELECT 1 FROM stock_groups WHERE id = ? AND user_id = ?",
                                (group_id, user_id)).fetchone() is not None


# ------------------------------------------------------------------ 종목
def list_watched(db: Path, user_id: int, stock_type: str = 'DAILY') -> list[dict]:
    return rows_to_dicts(get_conn(db).execute("""
        SELECT s.id, s.symbol, s.name, s.market, s.created_at, s.group_id,
               g.name as group_name,
               MAX(dp.date) as last_date,
               COUNT(dp.id) as data_count
        FROM stocks s
        LEFT JOIN stock_groups g ON s.group_id = g.id
        LEFT JOIN daily_prices dp ON s.id = dp.stock_id
        WHERE s.user_id = ? AND s.stock_type = ?
        GROUP BY s.id
        ORDER BY g.name ASC, s.created_at DESC
    """, (user_id, stock_type)))


def get_stock(db: Path, user_id: int, stock_id: int) -> dict | None:
    row = get_conn(db).execute("SELECT * FROM stocks WHERE id = ? AND user_id = ?", (stock_id, user_id)).fetchone()
    return dict(row) if row else None


def get_or_create_stock(db: Path, user_id: int, symbol: str, name: str, stock_type: str = 'DAILY',
                        group_id: int | None = None) -> int:
    """레거시 동일: 이미 있으면 그룹만 갱신"""
    with transaction(db) as conn:
        row = conn.execute("SELECT id, group_id FROM stocks WHERE symbol = ? AND user_id = ? AND stock_type = ?",
                           (symbol, user_id, stock_type)).fetchone()
        if row:
            if row[1] != group_id:
                conn.execute("UPDATE stocks SET group_id = ? WHERE id = ?", (group_id, row[0]))
            return row[0]
        return conn.execute("INSERT INTO stocks (symbol, name, user_id, stock_type, group_id) VALUES (?, ?, ?, ?, ?)",
                            (symbol, name, user_id, stock_type, group_id)).lastrowid


def delete_stock(db: Path, user_id: int, stock_id: int) -> bool:
    with transaction(db) as conn:
        if not conn.execute("SELECT 1 FROM stocks WHERE id = ? AND user_id = ?", (stock_id, user_id)).fetchone():
            return False
        conn.execute("DELETE FROM consensus_data WHERE stock_id = ?", (stock_id,))
        conn.execute("DELETE FROM daily_prices WHERE stock_id = ?", (stock_id,))
        conn.execute("DELETE FROM stocks WHERE id = ?", (stock_id,))
        return True


def save_daily_prices_bulk(db: Path, stock_id: int, records: list) -> int:
    with transaction(db) as conn:
        cur = conn.executemany("""
            INSERT OR IGNORE INTO daily_prices
            (stock_id, date, open_price, high_price, low_price, close_price, volume, market_cap)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, [(stock_id, r['date'], r['open'], r['high'], r['low'], r['close'], r['volume'], r.get('market_cap'))
              for r in records])
        return cur.rowcount


def daily_prices(db: Path, user_id: int, stock_id: int, limit: int = 60) -> list[dict] | None:
    if not get_stock(db, user_id, stock_id):
        return None
    return rows_to_dicts(get_conn(db).execute("""
        SELECT date, open_price, high_price, low_price, close_price, volume, market_cap
        FROM daily_prices WHERE stock_id = ? ORDER BY date DESC LIMIT ?
    """, (stock_id, limit)))


# ------------------------------------------------------------------ 컨센서스
def save_consensus(db: Path, stock_id: int, records: list) -> int:
    with transaction(db) as conn:
        for r in records:
            conn.execute("""
                INSERT INTO consensus_data (stock_id, year, item_name, value, is_estimate, updated_at)
                VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(stock_id, year, item_name)
                DO UPDATE SET value = excluded.value, is_estimate = excluded.is_estimate, updated_at = CURRENT_TIMESTAMP
            """, (stock_id, r['year'], CONSENSUS_ITEM, r['value'], r['is_estimate']))
    return len(records)


def consensus_data(db: Path, user_id: int, stock_id: int) -> list[dict] | None:
    if not get_stock(db, user_id, stock_id):
        return None
    return rows_to_dicts(get_conn(db).execute("""
        SELECT year, item_name, value, is_estimate, updated_at
        FROM consensus_data WHERE stock_id = ? ORDER BY year ASC
    """, (stock_id,)))


def consensus_summary(db: Path, user_id: int) -> list[dict]:
    return rows_to_dicts(get_conn(db).execute("""
        SELECT
            s.id as stock_id,
            s.symbol,
            s.name,
            MAX(CASE WHEN cd.year = '2026' THEN cd.value END) as y2026,
            MAX(CASE WHEN cd.year = '2027' THEN cd.value END) as y2027,
            MAX(CASE WHEN cd.year = '2028' THEN cd.value END) as y2028,
            MAX(cd.updated_at) as updated_at
        FROM stocks s
        LEFT JOIN consensus_data cd ON s.id = cd.stock_id AND cd.item_name = ?
        WHERE s.user_id = ?
        GROUP BY s.id
        ORDER BY s.name ASC
    """, (CONSENSUS_ITEM, user_id)))


# ------------------------------------------------------------------ 수집 (Worker에서 실행)
def fetch_and_store_daily(db: Path, stock_id: int, symbol: str, pages: int, fetch_fn=None) -> dict:
    if fetch_fn is None:
        from backend.services.market_fetch_core import fetch_stock_data as fetch_fn
    name, records = fetch_fn(symbol, pages=pages)
    inserted = save_daily_prices_bulk(db, stock_id, records) if records else 0
    return {"name": name, "fetched": len(records), "inserted": inserted}


def fetch_and_store_consensus(db: Path, stock_id: int, symbol: str, fetch_fn=None) -> dict:
    if fetch_fn is None:
        from backend.services.market_fetch_core import fetch_consensus_data as fetch_fn
    data = fetch_fn(symbol)
    if not data:
        return {"fetched": 0}
    return {"name": data.get("name"), "fetched": save_consensus(db, stock_id, data["records"])}


def scheduled_targets(db: Path) -> list[dict]:
    """
    평일 18:00 자동 수집 대상: 사용자가 등록한 DAILY 종목 전체.
    레거시는 user_id=NULL 종목에 저장하던 버그가 있어, 각 종목 id에 직접 저장하도록 수정 (ADR-009).
    """
    return rows_to_dicts(get_conn(db).execute(
        "SELECT id, symbol, name, user_id FROM stocks WHERE stock_type = 'DAILY' AND user_id IS NOT NULL ORDER BY id"))
