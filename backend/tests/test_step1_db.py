"""Step 1: DB 계층 — 마이그레이션 안전성, 데이터 불변, 조회 결과 동일성, 성능, 경로 가드"""
from __future__ import annotations

import hashlib
import sqlite3
import sys
import time
from pathlib import Path

import pytest

from backend.core.config import PROD_CHROMA_PATH, PROD_DB_PATH, UnsafePathError, build_settings
from backend.core.migrations import MIGRATIONS, migrate

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))

USER_TABLES_SQL = "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name != 'schema_migrations' ORDER BY name"


def _columns(db: Path) -> dict[str, list[str]]:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    out = {name: [r[1] for r in conn.execute(f'PRAGMA table_info("{name}")')] for (name,) in conn.execute(USER_TABLES_SQL)}
    conn.close()
    return out


def _fingerprint(db: Path, columns: dict[str, list[str]] | None = None) -> dict[str, tuple[int, str]]:
    """테이블별 (행 수, 전체 행 해시) — 데이터 불변 검증용. columns 지정 시 해당 컬럼만(ADD COLUMN 허용)"""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    out = {}
    for (name,) in conn.execute(USER_TABLES_SQL):
        if name.endswith(("_data", "_idx", "_docsize", "_config")) or name == "sqlite_stat1":
            continue
        h = hashlib.sha256()
        n = 0
        cols = ", ".join(f'"{c}"' for c in columns[name]) if columns and name in columns else "*"
        for row in conn.execute(f'SELECT {cols} FROM "{name}" ORDER BY rowid'):
            h.update(repr(row).encode())
            n += 1
        out[name] = (n, h.hexdigest())
    conn.close()
    return out


def test_empty_db_has_full_schema(empty_db, prod_copy_pristine):
    conn_e = sqlite3.connect(empty_db)
    conn_p = sqlite3.connect(f"file:{prod_copy_pristine}?mode=ro", uri=True)
    tables_e = {r[0] for r in conn_e.execute(USER_TABLES_SQL)} - {"sqlite_stat1"}
    tables_p = {r[0] for r in conn_p.execute(USER_TABLES_SQL)}
    assert tables_p <= tables_e
    # 기존 컬럼은 이름·순서 그대로, 추가는 뒤에 붙는 것만 허용 (ADD-only)
    allowed_added = {"sessions": ["user_id", "last_seen_at"], "rag_chat_history": ["citations_json"],
                     "insights": ["media_meta_json"]}
    for t in tables_p:
        cols_e = [r[1] for r in conn_e.execute(f'PRAGMA table_info("{t}")')]
        cols_p = [r[1] for r in conn_p.execute(f'PRAGMA table_info("{t}")')]
        assert cols_e[:len(cols_p)] == cols_p, t
        assert cols_e[len(cols_p):] == allowed_added.get(t, []), t


@pytest.mark.slow
def test_migration_preserves_data_and_is_idempotent(prod_copy_pristine, prod_copy_migrated):
    before = _fingerprint(prod_copy_pristine)
    after = _fingerprint(prod_copy_migrated, columns=_columns(prod_copy_pristine))  # 기존 컬럼 값 불변
    assert {t: after[t] for t in before} == before  # 기존 테이블 데이터 불변
    added = set(after) - set(before)
    market_tables = {"market_instruments", "market_sources", "market_quotes_latest", "market_quotes_daily",
                     "market_source_health", "market_rate_limits", "market_usage_daily"}  # v20 (ADR-020)
    assert added <= {"jobs", "feed_cache"} | market_tables and all(after[t][0] == 0 for t in added)  # 추가는 빈 신규 테이블만 (ADD-only)
    assert migrate(prod_copy_migrated) == []  # 재실행 시 적용 없음
    conn = sqlite3.connect(prod_copy_migrated)
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    versions = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
    assert versions == {v for v, _, _ in MIGRATIONS}


@pytest.mark.slow
def test_legacy_init_functions_still_work(prod_copy_rw):
    """레거시 Streamlit의 매 리런 초기화가 마이그레이션된 DB에서 정상 동작 (롤백 경로)"""
    from backend.tools.legacy_loader import load_legacy
    import retrieval
    import search_quality_log
    import wiki

    ns = load_legacy(["init_database"], db_path=prod_copy_rw)
    ns.init_database()
    wiki.init_wiki_tables(str(prod_copy_rw))
    retrieval.init_retrieval_tables(str(prod_copy_rw))
    search_quality_log.init_log_table(str(prod_copy_rw))


WIKI_CALLS = [
    ("entities", lambda w, db: w.get_wiki_entities(str(db), 1, limit=500), "mention_count"),
    ("entities_company", lambda w, db: w.get_wiki_entities(str(db), 1, entity_type="COMPANY", limit=100), "mention_count"),
    ("claims", lambda w, db: w.get_all_claims(str(db), 1, limit=100), "source_date"),
    ("channels", lambda w, db: w.get_channel_summary(str(db), 1), "insight_count"),
    ("stats", lambda w, db: w.get_extraction_stats(str(db), 1), None),
]


def _legacy_wiki_module(tmp_path):
    """git main 브랜치의 wiki.py (마이그레이션 이전 원본)"""
    import importlib.util
    import subprocess

    src = subprocess.run(["git", "show", "main:wiki.py"], cwd=REPO_ROOT, capture_output=True, check=True).stdout
    p = tmp_path / "wiki_legacy.py"
    p.write_bytes(src)
    spec = importlib.util.spec_from_file_location("wiki_legacy", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.slow
def test_wiki_queries_deterministic_and_fast(prod_copy_pristine, prod_copy_migrated):
    """인덱스 유무와 무관하게 결과가 완전히 동일하고(보조 정렬 키로 결정적), 마이그레이션 후 빠름"""
    import wiki

    for name, fn, _ in WIKI_CALLS:
        before = fn(wiki, prod_copy_pristine)
        t0 = time.perf_counter()
        after = fn(wiki, prod_copy_migrated)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        assert before == after, name
        assert elapsed_ms < 500, f"{name}: {elapsed_ms:.0f}ms"


@pytest.mark.slow
def test_wiki_queries_semantically_equal_to_legacy(tmp_path, prod_copy_pristine):
    """
    레거시(main) 대비: 1차 정렬 키 순서가 같고, 동점 그룹 내 행 집합이 같음.
    (레거시의 동점 순서는 실행 계획에 따라 임의 — ADR-006)
    LIMIT 경계의 동점 그룹은 어떤 행이 포함될지 레거시에서도 비결정적이므로 제외합니다.
    """
    import itertools

    import wiki

    legacy = _legacy_wiki_module(tmp_path)
    for name, fn, key in WIKI_CALLS:
        a, b = fn(legacy, prod_copy_pristine), fn(wiki, prod_copy_pristine)
        if key is None:
            assert a == b, name
            continue
        assert [r[key] for r in a] == [r[key] for r in b], name
        if name == "channels":
            # 중첩 목록(LIMIT 5)은 경계 동점이 비결정적이므로 정렬 키 순서와 스칼라 필드만 비교
            assert {r["channel_title"] for r in a} == {r["channel_title"] for r in b}
            by_title = {r["channel_title"]: r for r in b}
            for x in a:
                y = by_title[x["channel_title"]]
                assert x["insight_count"] == y["insight_count"]
                assert x["sentiment_distribution"] == y["sentiment_distribution"]
                assert [t["cnt"] for t in x["recent_topics"]] == [t["cnt"] for t in y["recent_topics"]]
                assert [c["source_date"] for c in x["recent_claims"]] == [c["source_date"] for c in y["recent_claims"]]
            continue
        ga = [list(g) for _, g in itertools.groupby(a, key=lambda r: r[key])]
        gb = [list(g) for _, g in itertools.groupby(b, key=lambda r: r[key])]
        for x, y in zip(ga[:-1], gb[:-1]):  # 마지막(경계) 그룹 제외
            assert sorted(map(repr, x)) == sorted(map(repr, y)), name


@pytest.mark.slow
def test_sidebar_list_query_uses_covering_index(prod_copy_migrated):
    conn = sqlite3.connect(prod_copy_migrated)
    q = ("SELECT id, video_id, video_url, title, created_at, published_at, category, channel_title "
         "FROM insights WHERE user_id = ? ORDER BY created_at DESC")
    plan = " ".join(str(r) for r in conn.execute("EXPLAIN QUERY PLAN " + q, (1,)))
    assert "COVERING INDEX" in plan


def test_guard_blocks_production_paths_outside_production():
    with pytest.raises(UnsafePathError):
        build_settings({"APP_ENV": "dev", "INSIGHT_DB_PATH": str(PROD_DB_PATH)})
    with pytest.raises(UnsafePathError):
        build_settings({"APP_ENV": "test", "CHROMA_PATH": str(PROD_CHROMA_PATH)})
    s = build_settings({"APP_ENV": "production"})
    assert s.db_path == PROD_DB_PATH and s.llm_mode == "live"
    assert build_settings({"APP_ENV": "dev"}).llm_mode == "mock"


def test_concurrent_migrate_waits_and_applies_once(tmp_path, monkeypatch):
    """API·Worker 동시 기동: 한쪽이 긴 마이그레이션 중이어도 다른 쪽은 실패하지 않고, 각 버전은 1회만 적용"""
    import threading

    import backend.core.migrations as mig

    calls = []
    slow_version = 999

    def slow(conn):
        calls.append(threading.get_ident())
        time.sleep(6.5)  # 기본 busy_timeout(5s)보다 김

    monkeypatch.setattr(mig, "MIGRATIONS", list(mig.MIGRATIONS))
    mig.register(slow_version, "slow_test", slow)
    db = tmp_path / "race.db"
    migrate(db)  # 기본 스키마 생성 후 slow 버전 제거 → 두 프로세스가 slow만 경쟁하게
    with sqlite3.connect(db) as c:
        c.execute("DELETE FROM schema_migrations WHERE version = ?", (slow_version,))
    calls.clear()

    errors, results = [], []

    def run():
        try:
            results.append(migrate(db))
        except Exception as e:  # pragma: no cover - 실패 시 원인 표시
            errors.append(e)

    ts = [threading.Thread(target=run) for _ in range(2)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert not errors, errors
    assert len(calls) == 1
    assert sorted(results, key=len) == [[], [slow_version]]
