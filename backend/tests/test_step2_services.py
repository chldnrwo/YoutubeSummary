"""Step 2: 서비스 계층 — Frozen 동일성, 레거시 대비 결과 동일성, 사용자 범위 제한, mock 분석 경로"""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from backend.core import llm_mock
from backend.tools.legacy_loader import load_legacy

LEGACY_READ_FUNCS = [
    "get_all_insights", "get_rag_sessions", "get_rag_history", "get_all_newspapers", "get_watched_stocks",
    "get_groups", "get_daily_prices", "get_consensus_data", "get_all_consensus_summary",
    "get_read_insight_ids", "get_hidden_video_ids",
]


def _rows(x):
    return [dict(r) for r in x]


@pytest.fixture(scope="module")
def legacy(prod_copy_migrated):
    return load_legacy(LEGACY_READ_FUNCS, db_path=prod_copy_migrated)


# ---------------------------------------------------------------- Frozen
def test_frozen_regions_identical_to_main():
    from backend.tools.check_frozen import check

    assert check() == []


# ---------------------------------------------------------------- 레거시 동일성 (읽기)
@pytest.mark.slow
def test_insight_list_matches_legacy(legacy, prod_copy_migrated):
    from backend.services import insights

    a = _rows(legacy.get_all_insights(user_id=1))
    b = insights.list_insights(prod_copy_migrated, 1)
    assert [r["created_at"] for r in a] == [r["created_at"] for r in b]
    assert sorted(a, key=lambda r: r["id"]) == sorted(b, key=lambda r: r["id"])
    # 키셋 페이지네이션이 전체 목록을 빠짐없이 순회
    seen, cur = [], None
    while True:
        page = insights.list_insights(prod_copy_migrated, 1, limit=500, cursor=cur)
        if not page:
            break
        seen += [r["id"] for r in page]
        cur = (page[-1]["created_at"], page[-1]["id"])
    assert seen == [r["id"] for r in b]


@pytest.mark.slow
def test_bucket_counts_match_legacy_sidebar(legacy, prod_copy_migrated):
    from backend.services import insights

    now = datetime.utcnow()
    today = week = past = 0
    for ins in legacy.get_all_insights(user_id=1):
        try:
            created = datetime.strptime(ins["created_at"][:19], "%Y-%m-%d %H:%M:%S")
        except Exception:
            created = now
        diff = (now - created).total_seconds()
        if diff <= 24 * 3600:
            today += 1
        elif diff <= 168 * 3600:
            week += 1
        else:
            past += 1
    c = insights.bucket_counts(prod_copy_migrated, 1, now=now)
    assert (c["today"], c["week"], c["past"]) == (today, week, past)


@pytest.mark.slow
def test_other_reads_match_legacy(legacy, prod_copy_migrated):
    from backend.services import insights, newspapers, rag_store, stocks

    db = prod_copy_migrated
    assert legacy.get_rag_sessions(1) == rag_store.list_sessions(db, 1)
    for s in rag_store.list_sessions(db, 1):
        new = [{k: h[k] for k in ("query", "response", "created_at")} for h in rag_store.history(db, 1, s["id"], 50)]  # citations는 신규 추가 필드
        assert legacy.get_rag_history(1, limit=50, session_id=s["id"]) == new
    assert _rows(legacy.get_all_newspapers(1)) == newspapers.list_newspapers(db, 1)
    for t in ("DAILY", "CONSENSUS"):
        assert _rows(legacy.get_watched_stocks(1, t)) == stocks.list_watched(db, 1, t)
        assert _rows(legacy.get_groups(1, t)) == stocks.list_groups(db, 1, t)
    for s in stocks.list_watched(db, 1, "DAILY")[:5] + stocks.list_watched(db, 1, "CONSENSUS")[:5]:
        assert _rows(legacy.get_daily_prices(s["id"], 60)) == stocks.daily_prices(db, 1, s["id"], 60)
        assert _rows(legacy.get_consensus_data(s["id"])) == stocks.consensus_data(db, 1, s["id"])
    assert _rows(legacy.get_all_consensus_summary(1)) == stocks.consensus_summary(db, 1)
    assert legacy.get_read_insight_ids(1) == insights.read_ids(db, 1)
    assert legacy.get_hidden_video_ids(1) == insights.hidden_ids(db, 1)


# ---------------------------------------------------------------- 사용자 범위 제한
@pytest.mark.slow
def test_user_scoping_blocks_cross_user_access(prod_copy_rw):
    from backend.services import insights, rag_store, stocks

    db = prod_copy_rw
    other = insights.upsert_user(db, "UC_other_user", "다른 사용자")
    assert other != 1
    victim = insights.list_insights(db, 1, limit=1)[0]["id"]
    assert insights.get_insight(db, other, victim) is None
    assert insights.delete_insight(db, other, victim) is None
    assert insights.mark_read(db, other, victim) is False
    assert insights.get_insight(db, 1, victim) is not None  # 원 소유자는 그대로
    assert insights.list_insights(db, other) == []
    sess = rag_store.list_sessions(db, 1)
    if sess:
        assert rag_store.delete_session(db, other, sess[0]["id"]) is False
        assert rag_store.owns_session(db, 1, sess[0]["id"])
    st = stocks.list_watched(db, 1, "DAILY")
    if st:
        assert stocks.daily_prices(db, other, st[0]["id"]) is None
        assert stocks.delete_stock(db, other, st[0]["id"]) is False
    grp = stocks.list_groups(db, 1, "DAILY")
    if grp:
        assert stocks.delete_group(db, other, grp[0]["id"]) is False


@pytest.mark.slow
def test_delete_insight_removes_fts_entry(prod_copy_rw):
    from backend.services import insights

    db = prod_copy_rw
    target = insights.list_insights(db, 1, limit=1)[0]
    conn = sqlite3.connect(db, isolation_level=None)
    word = conn.execute("SELECT title FROM insights WHERE id = ?", (target["id"],)).fetchone()[0].split()[0]
    hits = lambda: {r[0] for r in conn.execute("SELECT rowid FROM insights_fts WHERE insights_fts MATCH ?", (f'"{word}"',))}
    assert target["id"] in hits()
    assert insights.delete_insight(db, 1, target["id"])["video_id"] == target["video_id"]
    assert target["id"] not in hits()
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    conn.execute("INSERT INTO insights_fts(insights_fts) VALUES('integrity-check')")


# ---------------------------------------------------------------- 표시 정규화
def test_display_normalization_handles_legacy_json_formats():
    from backend.services.display import normalize_for_detail, normalize_for_summary

    md = "# 제목\n\n## Part 1. 본문"
    assert normalize_for_detail("제목", md) == ("제목", md)
    js = '```json\n{"title": "JSON 제목", "category": "경제", "analysis": "줄1\\n줄2"}\n```'
    assert normalize_for_detail("분석 완료", js) == ("JSON 제목", "줄1\n줄2")
    truncated = '{"title": "잘린 제목", "analysis": "내용 \\"인용\\" 계속'
    t, a = normalize_for_detail(None, truncated)
    assert t == "잘린 제목" and a.startswith("내용")
    assert normalize_for_summary(js) == "줄1\n줄2"
    assert normalize_for_summary(None) == ""


# ---------------------------------------------------------------- 분석 경로 (mock)
def test_analysis_request_identical_to_legacy_under_mock(tmp_path):
    """신규 서비스와 레거시 원본이 SDK에 보내는 요청(모델·시스템 프롬프트·본문)과 결과가 완전히 같음"""
    from backend.core.migrations import migrate
    from backend.services import analysis
    from backend.tools.legacy_loader import ANALYSIS_NAMES

    llm_mock.install()
    db = tmp_path / "a.db"
    migrate(db)
    transcript = "테스트 자막 " * 50
    for option, model in [("flash-lite", "gemini-3.5-flash-lite"), ("flash", "gemini-3.8-flash")]:
        llm_mock.reset_calls()
        new = analysis.run_analysis(transcript, "k", option)
        new_req = [c for c in llm_mock.CALLS if c["kind"] == "genai.generate_content"]
        llm_mock.reset_calls()
        legacy_ns = load_legacy(ANALYSIS_NAMES, db_path=db)
        old = legacy_ns.analyze_with_gemini(transcript, "k", force_model=model, qwen_api_key="")
        old_req = [c for c in llm_mock.CALLS if c["kind"] == "genai.generate_content"]
        assert new == old
        assert new_req == old_req and len(new_req) == 1
        assert new_req[0]["model"] == model
        assert new_req[0]["system_instruction"] == legacy_ns.A_PLUS_SYSTEM_PROMPT_V2


def test_newspaper_build_matches_legacy_format(prod_copy_rw):
    from backend.services import newspapers

    calls = []

    def fake_section(cat, text, key):
        calls.append(cat)
        return f"기사({cat})"

    start, end = date(2026, 11, 1), date(2026, 11, 7)
    res = newspapers.build_newspaper(prod_copy_rw, 1, start, end, "k", generate_section=fake_section)
    assert res and res["target_period"] == "2026-11-01 ~ 2026-11-07"
    saved = newspapers.list_newspapers(prod_copy_rw, 1)[0]
    assert saved["content"].startswith("# 🗞️ Insight Magazine (2026-11-01 ~ 2026-11-07)")
    assert calls and set(calls) <= set(newspapers.NEWSPAPER_CATEGORIES)
    assert newspapers.build_newspaper(prod_copy_rw, 1, date(1990, 1, 1), date(1990, 1, 2), "k",
                                      generate_section=fake_section) is None


def test_feed_fetch_parallel_and_sorted(monkeypatch):
    from backend.services import youtube

    subs = [{"channel_id": f"c{i}"} for i in range(20)]
    monkeypatch.setattr(youtube, "get_subscriptions", lambda yt: subs)
    monkeypatch.setattr(youtube, "get_recent_videos", lambda yt, cid, days: [
        {"video_id": f"{cid}v", "published_at": f"2026-12-{int(cid[1:]) + 1:02d}T00:00:00Z"}])
    vids = youtube.fetch_feed(lambda: object(), days=30)
    assert len(vids) == 20
    assert [v["published_at"] for v in vids] == sorted((v["published_at"] for v in vids), reverse=True)


def test_upsert_user_assigns_orphans_only_for_first_user(empty_db):
    from backend.services import insights

    conn = sqlite3.connect(empty_db)
    conn.execute("INSERT INTO insights (video_id, video_url, analysis_result) VALUES ('v1', 'u', 'a')")
    conn.execute("INSERT INTO stocks (symbol, name) VALUES ('005930', '삼성전자')")
    conn.execute("INSERT INTO stocks (symbol, name) VALUES ('005930', '삼성전자')")  # 스케줄러 버그로 생긴 중복 NULL 종목
    conn.commit()
    first = insights.upsert_user(empty_db, "UC1", "첫 사용자")
    assert conn.execute("SELECT user_id FROM insights").fetchone()[0] == first
    conn.execute("INSERT INTO stocks (symbol, name) VALUES ('000660', 'SK하이닉스')")
    conn.execute("INSERT INTO stocks (symbol, name) VALUES ('000660', 'SK하이닉스')")
    conn.commit()
    second = insights.upsert_user(empty_db, "UC2", "두 번째")  # 레거시는 여기서 IntegrityError
    assert second != first
    assert insights.upsert_user(empty_db, "UC2", "이름 변경") == second
