"""
시세 저장소 (마이그레이션 v20, ADD-only) — SQL은 여기에만 둔다

- 시세 데이터와 계좌·보유 데이터는 분리한다(보유는 Phase 2에서 instrument_id를 참조).
- 같은 종목을 여러 계좌가 보유해도 수집 단위는 (provider, external_id) 하나다 (market_sources UNIQUE).
- 외래 키는 연결 PRAGMA가 OFF(ADR-005)이므로 트리거로 강제한다.
- 오래된 수집 결과가 최신 시세를 덮어쓰지 않도록 upsert 조건에 fetched_at(요청 시작 시각) 순서를 둔다.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable

from backend.core.db import get_conn, transaction
from backend.core.migrations import register
from backend.market import calendars
from backend.market.models import (FetchResult, InvalidValue, Quote, SourceRef, format_decimal, from_iso,
                                   parse_currency, to_iso)
from backend.market.redact import mask

_PRICE_CHECK = ("price GLOB '[0-9]*' AND price NOT GLOB '*[^0-9.]*' AND price NOT GLOB '*.*.*' "
                "AND length(price) <= 25 AND CAST(price AS REAL) > 0")
_ASOF_CHECK = ("((as_of_basis = 'observed' AND as_of IS NULL) OR (as_of_basis <> 'observed' AND as_of IS NOT NULL))")
_PRICE_TYPES = "('trade','ask','bid','estimate','reference')"

_V20_TABLES = [
    """CREATE TABLE market_instruments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        asset_class TEXT NOT NULL CHECK (asset_class GLOB '[A-Z]*' AND asset_class NOT GLOB '*[^A-Z_]*' AND length(asset_class) <= 20),
        name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
        exchange TEXT CHECK (exchange IS NULL OR (length(exchange) = 4 AND exchange NOT GLOB '*[^A-Z]*')),
        country TEXT CHECK (country IS NULL OR (length(country) = 2 AND country NOT GLOB '*[^A-Z]*')),
        currency TEXT NOT NULL CHECK (length(currency) = 3 AND currency NOT GLOB '*[^A-Z]*'),
        meta_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(meta_json)),
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)""",
    "CREATE INDEX ix_market_instruments_class ON market_instruments(asset_class, active)",
    """CREATE TABLE market_sources (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        instrument_id INTEGER NOT NULL REFERENCES market_instruments(id),
        provider TEXT NOT NULL CHECK (provider GLOB '[a-z]*' AND provider NOT GLOB '*[^a-z0-9_]*' AND length(provider) <= 32),
        external_id TEXT NOT NULL CHECK (length(external_id) BETWEEN 1 AND 200),
        meta_json TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(meta_json)),
        active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE (provider, external_id))""",
    "CREATE INDEX ix_market_sources_instrument ON market_sources(instrument_id)",
    "CREATE INDEX ix_market_sources_collect ON market_sources(provider, active)",
    f"""CREATE TABLE market_quotes_latest (
        source_id INTEGER NOT NULL REFERENCES market_sources(id),
        price_type TEXT NOT NULL CHECK (price_type IN {_PRICE_TYPES}),
        session TEXT NOT NULL CHECK (session IN ('regular','close','extended','continuous','none')),
        price TEXT NOT NULL CHECK ({_PRICE_CHECK}),
        currency TEXT NOT NULL CHECK (length(currency) = 3),
        as_of TEXT,
        as_of_basis TEXT NOT NULL CHECK (as_of_basis IN ('source','session_close','observed')),
        fetched_at TEXT NOT NULL,
        sample_count INTEGER, low TEXT, high TEXT,
        extra_json TEXT CHECK (extra_json IS NULL OR json_valid(extra_json)),
        PRIMARY KEY (source_id, price_type, session),
        CHECK {_ASOF_CHECK})""",
    """CREATE TABLE market_source_health (
        source_id INTEGER PRIMARY KEY REFERENCES market_sources(id),
        last_attempt_at TEXT, last_success_at TEXT, last_error TEXT,
        fail_streak INTEGER NOT NULL DEFAULT 0 CHECK (fail_streak >= 0))""",
    f"""CREATE TABLE market_quotes_daily (
        source_id INTEGER NOT NULL REFERENCES market_sources(id),
        price_type TEXT NOT NULL CHECK (price_type IN {_PRICE_TYPES}),
        date TEXT NOT NULL CHECK (date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),
        price TEXT NOT NULL CHECK ({_PRICE_CHECK}),
        currency TEXT NOT NULL CHECK (length(currency) = 3),
        session TEXT NOT NULL, as_of TEXT,
        as_of_basis TEXT NOT NULL CHECK (as_of_basis IN ('source','session_close','observed')),
        fetched_at TEXT NOT NULL, sample_count INTEGER,
        PRIMARY KEY (source_id, price_type, date),
        CHECK {_ASOF_CHECK})""",
    """CREATE TABLE market_rate_limits (
        bucket TEXT PRIMARY KEY, next_at REAL NOT NULL DEFAULT 0,
        penalty_until REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL)""",
    """CREATE TABLE market_usage_daily (
        bucket TEXT NOT NULL, day TEXT NOT NULL, calls INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (bucket, day))""",
]


def _fk_triggers() -> list[str]:
    """PRAGMA foreign_keys=OFF 에서도 동작하는 참조 무결성 (자식 쓰기는 부모 필수, 자식이 있는 부모는 삭제 금지)"""
    out = []
    parent_exists = {
        "market_sources": ("instrument_id", "market_instruments"),
        "market_quotes_latest": ("source_id", "market_sources"),
        "market_quotes_daily": ("source_id", "market_sources"),
        "market_source_health": ("source_id", "market_sources"),
    }
    for child, (col, parent) in parent_exists.items():
        cond = f"NOT EXISTS (SELECT 1 FROM {parent} WHERE id = NEW.{col})"
        msg = f"RAISE(ABORT, '{child}.{col}: 부모 {parent} 없음')"
        out.append(f"CREATE TRIGGER trg_{child}_fk_ins BEFORE INSERT ON {child} WHEN {cond} BEGIN SELECT {msg}; END")
        out.append(f"CREATE TRIGGER trg_{child}_fk_upd BEFORE UPDATE OF {col} ON {child} WHEN {cond} BEGIN SELECT {msg}; END")
    out.append("CREATE TRIGGER trg_market_instruments_del BEFORE DELETE ON market_instruments "
               "WHEN EXISTS (SELECT 1 FROM market_sources WHERE instrument_id = OLD.id) "
               "BEGIN SELECT RAISE(ABORT, 'market_instruments: 매핑된 source가 있어 삭제할 수 없습니다(비활성화 사용)'); END")
    out.append("CREATE TRIGGER trg_market_sources_del BEFORE DELETE ON market_sources "
               "WHEN EXISTS (SELECT 1 FROM market_quotes_latest WHERE source_id = OLD.id) "
               "OR EXISTS (SELECT 1 FROM market_quotes_daily WHERE source_id = OLD.id) "
               "OR EXISTS (SELECT 1 FROM market_source_health WHERE source_id = OLD.id) "
               "BEGIN SELECT RAISE(ABORT, 'market_sources: 시세 기록이 있어 삭제할 수 없습니다(비활성화 사용)'); END")
    return out


def _m020_market(conn: sqlite3.Connection) -> None:
    """문장마다 실행한다 (executescript는 진행 중인 트랜잭션을 커밋해 원자성이 깨짐)"""
    for stmt in _V20_TABLES + _fk_triggers():
        conn.execute(stmt)


register(20, "market core", _m020_market)

# ---------------------------------------------------------------- 입력 검증
_ASSET_CLASS_RE = re.compile(r"^[A-Z][A-Z_]{0,19}$")
_PROVIDER_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_COUNTRY_RE = re.compile(r"^[A-Z]{2}$")


def _json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str, sort_keys=True)


def create_instrument(db: Path, *, asset_class: str, name: str, currency: str, exchange: str | None = None,
                      country: str | None = None, meta: dict | None = None) -> int:
    if not _ASSET_CLASS_RE.match(asset_class or ""):
        raise InvalidValue("asset_class 형식이 올바르지 않습니다")
    if not (name and 1 <= len(name) <= 200):
        raise InvalidValue("name은 1~200자여야 합니다")
    parse_currency(currency)
    if exchange is not None:
        calendars.exchange(exchange)   # 모르는 거래소는 달력부터 추가해야 한다
    if country is not None and not _COUNTRY_RE.match(country):
        raise InvalidValue("country는 ISO 3166 대문자 2자리여야 합니다")
    with transaction(db) as c:
        return c.execute("INSERT INTO market_instruments (asset_class, name, exchange, country, currency, meta_json) "
                         "VALUES (?, ?, ?, ?, ?, ?)",
                         (asset_class, name, exchange, country, currency, _json_dumps(meta or {}))).lastrowid


def add_source(db: Path, instrument_id: int, provider: str, external_id: str, meta: dict | None = None) -> int:
    """provider가 코드에 존재하는지는 호출하는 계층(API·CLI)이 PROVIDERS로 판정한다 — DB는 형식만 본다"""
    if not _PROVIDER_RE.match(provider or ""):
        raise InvalidValue("provider 형식이 올바르지 않습니다")
    if not (external_id and 1 <= len(external_id) <= 200):
        raise InvalidValue("external_id는 1~200자여야 합니다")
    try:
        with transaction(db) as c:
            return c.execute("INSERT INTO market_sources (instrument_id, provider, external_id, meta_json) VALUES (?, ?, ?, ?)",
                             (instrument_id, provider, external_id, _json_dumps(meta or {}))).lastrowid
    except sqlite3.IntegrityError as e:
        if "UNIQUE" in str(e):
            raise InvalidValue(f"이미 등록된 공급원 ID입니다: {provider}/{external_id}") from e
        raise


def set_instrument_active(db: Path, instrument_id: int, active: bool) -> bool:
    with transaction(db) as c:
        return c.execute("UPDATE market_instruments SET active = ? WHERE id = ?", (int(active), instrument_id)).rowcount == 1


def set_source_active(db: Path, source_id: int, active: bool) -> bool:
    with transaction(db) as c:
        return c.execute("UPDATE market_sources SET active = ? WHERE id = ?", (int(active), source_id)).rowcount == 1


# ---------------------------------------------------------------- 조회
_SOURCE_SQL = """
    SELECT s.id, s.instrument_id, s.provider, s.external_id, s.meta_json, s.created_at,
           i.asset_class, i.currency, i.exchange, i.country, i.name, i.meta_json AS imeta
    FROM market_sources s JOIN market_instruments i ON i.id = s.instrument_id"""


def _ref(r: sqlite3.Row) -> SourceRef:
    return SourceRef(source_id=r["id"], instrument_id=r["instrument_id"], provider=r["provider"],
                     external_id=r["external_id"], asset_class=r["asset_class"], currency=r["currency"],
                     exchange=r["exchange"], country=r["country"], name=r["name"],
                     meta=json.loads(r["meta_json"]), instrument_meta=json.loads(r["imeta"]), created_at=r["created_at"])


def load_sources(db: Path, provider: str | None = None, *, active_only: bool = True) -> list[SourceRef]:
    where, params = [], []
    if active_only:
        where.append("s.active = 1 AND i.active = 1")
    if provider:
        where.append("s.provider = ?")
        params.append(provider)
    sql = _SOURCE_SQL + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY s.id"
    return [_ref(r) for r in get_conn(db).execute(sql, params)]


def get_source(db: Path, source_id: int) -> SourceRef | None:
    r = get_conn(db).execute(_SOURCE_SQL + " WHERE s.id = ?", (source_id,)).fetchone()
    return _ref(r) if r else None


def latest_quotes(db: Path, source_ids: Iterable[int] | None = None) -> list[dict]:
    sql = "SELECT * FROM market_quotes_latest"
    params: list = []
    if source_ids is not None:
        ids = list(source_ids)
        if not ids:
            return []
        sql += f" WHERE source_id IN ({','.join('?' * len(ids))})"
        params = ids
    return [dict(r) for r in get_conn(db).execute(sql, params)]


def health_rows(db: Path) -> dict[int, dict]:
    return {r["source_id"]: dict(r) for r in get_conn(db).execute("SELECT * FROM market_source_health")}


def history(db: Path, source_id: int, price_type: str, days: int = 90) -> list[dict]:
    since = (datetime.now().date() - timedelta(days=days)).isoformat()
    return [dict(r) for r in get_conn(db).execute(
        "SELECT * FROM market_quotes_daily WHERE source_id = ? AND price_type = ? AND date >= ? ORDER BY date",
        (source_id, price_type, since))]


def fx_rate_on(db: Path, source_id: int, d: str) -> dict | None:
    """날짜 D 이전(포함)의 가장 최근 기준환율 (as-of 조인). 사용한 기준일을 함께 반환"""
    r = get_conn(db).execute(
        "SELECT date, price, currency FROM market_quotes_daily WHERE source_id = ? AND price_type = 'reference' "
        "AND date <= ? ORDER BY date DESC LIMIT 1", (source_id, d)).fetchone()
    return dict(r) if r else None


# ---------------------------------------------------------------- 쓰기 (순서 보장)
_UPSERT_LATEST = """
INSERT INTO market_quotes_latest (source_id, price_type, session, price, currency, as_of, as_of_basis, fetched_at,
                                  sample_count, low, high, extra_json)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(source_id, price_type, session) DO UPDATE SET
    price = excluded.price, currency = excluded.currency, as_of = excluded.as_of, as_of_basis = excluded.as_of_basis,
    fetched_at = excluded.fetched_at, sample_count = excluded.sample_count, low = excluded.low, high = excluded.high,
    extra_json = excluded.extra_json
WHERE excluded.fetched_at > market_quotes_latest.fetched_at
  AND (market_quotes_latest.as_of_basis <> 'source' OR excluded.as_of_basis <> 'source'
       OR excluded.as_of >= market_quotes_latest.as_of)"""

_UPSERT_DAILY = """
INSERT INTO market_quotes_daily (source_id, price_type, date, price, currency, session, as_of, as_of_basis, fetched_at, sample_count)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(source_id, price_type, date) DO UPDATE SET
    price = excluded.price, currency = excluded.currency, session = excluded.session, as_of = excluded.as_of,
    as_of_basis = excluded.as_of_basis, fetched_at = excluded.fetched_at, sample_count = excluded.sample_count
WHERE (excluded.session = 'close' AND market_quotes_daily.session <> 'close')
   OR (excluded.fetched_at > market_quotes_daily.fetched_at
       AND (market_quotes_daily.session <> 'close' OR excluded.session = 'close'))"""

_UPSERT_HEALTH = """
INSERT INTO market_source_health (source_id, last_attempt_at, last_success_at, last_error, fail_streak)
VALUES (?, ?, ?, ?, ?)
ON CONFLICT(source_id) DO UPDATE SET
    last_attempt_at = excluded.last_attempt_at,
    last_success_at = COALESCE(excluded.last_success_at, market_source_health.last_success_at),
    last_error = excluded.last_error,
    fail_streak = CASE WHEN excluded.last_success_at IS NOT NULL THEN 0 ELSE market_source_health.fail_streak + 1 END
WHERE excluded.last_attempt_at > COALESCE(market_source_health.last_attempt_at, '')"""


def _upsert_latest(c: sqlite3.Connection, source_id: int, q: Quote, fetched_iso: str) -> bool:
    return c.execute(_UPSERT_LATEST, (
        source_id, str(q.price_type), str(q.session), format_decimal(q.price), q.currency,
        to_iso(q.as_of) if q.as_of else None, str(q.as_of_basis), fetched_iso, q.sample_count,
        format_decimal(q.low) if q.low is not None else None, format_decimal(q.high) if q.high is not None else None,
        _json_dumps(dict(q.extra)) if q.extra else None)).rowcount == 1


def _upsert_daily(c: sqlite3.Connection, ref: SourceRef, q: Quote, fetched_at: datetime, fetched_iso: str) -> bool:
    d = calendars.snapshot_date(ref.provider, exchange_mic=ref.exchange, session=str(q.session),
                                as_of=q.as_of, fetched_at=fetched_at)
    return c.execute(_UPSERT_DAILY, (
        ref.source_id, str(q.price_type), d.isoformat(), format_decimal(q.price), q.currency, str(q.session),
        to_iso(q.as_of) if q.as_of else None, str(q.as_of_basis), fetched_iso, q.sample_count)).rowcount == 1


def record_result(db: Path, result: FetchResult, *, fetched_at: datetime, attempted_at: datetime | None = None,
                  guard: Callable[[sqlite3.Connection], None] | None = None) -> int:
    """수집 결과를 한 트랜잭션으로 기록하고 반영된 시세 행 수를 반환한다.
    - 성공: latest·daily upsert (더 오래된 결과는 무시) + health 성공
    - error: 가격은 건드리지 않고 health만 실패로 기록 (직전 정상값 유지)
    - skipped: 시도가 아니므로 아무것도 기록하지 않음 (장애 판정에 영향 없음)
    guard: 같은 트랜잭션에서 작업 리스를 확인해 리스를 잃은 늦은 쓰기를 막는다(jobs.checkpoint_in 등)."""
    if result.skipped is not None:
        return 0
    attempted = attempted_at or fetched_at
    f_iso, a_iso = to_iso(fetched_at), to_iso(attempted)
    applied = 0
    with transaction(db) as c:
        if guard is not None:
            guard(c)
        if result.error is None:
            for q in result.quotes:
                applied += _upsert_latest(c, result.ref.source_id, q, f_iso)
                _upsert_daily(c, result.ref, q, fetched_at, f_iso)
            c.execute(_UPSERT_HEALTH, (result.ref.source_id, a_iso, a_iso, None, 0))
        else:
            c.execute(_UPSERT_HEALTH, (result.ref.source_id, a_iso, None, mask(result.error)[:500], 1))
    return applied


def parse_row_times(row: dict) -> tuple[datetime | None, datetime]:
    """latest 행의 (as_of, fetched_at) → aware datetime"""
    return (from_iso(row["as_of"]) if row.get("as_of") else None), from_iso(row["fetched_at"])
