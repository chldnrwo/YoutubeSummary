"""Step 3: 영속 작업 큐·Worker·Chroma 동시성 — 중복 방지, 펜싱, 재시도, 체크포인트 재개, 정확히 1회 저장"""
from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

from backend.core import chroma, llm_mock
from backend.core.config import build_settings
from backend.services import jobs as jobq
from backend.services import pipeline
from backend.worker import Worker


@pytest.fixture()
def env(tmp_path, empty_db, monkeypatch):
    """빈 DB + 빈 Chroma(로컬 모드) + mock LLM"""
    settings = build_settings({"APP_ENV": "test", "INSIGHT_DB_PATH": str(empty_db),
                               "CHROMA_PATH": str(tmp_path / "chroma"), "LLM_MODE": "mock",
                               "INSIGHT_CONFIG_PATH": str(tmp_path / "config.json"),
                               "GOOGLE_API_KEY": "test-key"})
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    llm_mock.install()
    llm_mock.reset_calls()
    chroma.configure(settings)
    from backend.services import transcript_core
    monkeypatch.setattr(transcript_core, "DB_PATH", settings.db_path)
    monkeypatch.setattr(transcript_core, "_last_transcript_request_time", 0)
    conn = sqlite3.connect(empty_db)
    conn.execute("INSERT INTO users (id, channel_id, name) VALUES (1, 'UC1', 'u1')")
    conn.commit()
    yield settings
    chroma.configure(build_settings({"APP_ENV": "test"}))


def _no_throttle(monkeypatch):
    import random
    monkeypatch.setattr(random, "uniform", lambda a, b: 0.0)


def _count(db: Path, sql: str, params=()) -> int:
    return sqlite3.connect(db).execute(sql, params).fetchone()[0]


# ---------------------------------------------------------------- 큐 기본 보장
def test_enqueue_dedupes_active_and_once(env):
    db = env.db_path
    a, created_a = jobq.enqueue(db, "analyze_video", {"video_id": "v1"}, 1, dedupe_key="analyze:1:v1")
    b, created_b = jobq.enqueue(db, "analyze_video", {"video_id": "v1"}, 1, dedupe_key="analyze:1:v1")
    assert (a, created_a) == (b, True) or (created_a and not created_b and a == b)
    assert _count(db, "SELECT COUNT(*) FROM jobs") == 1
    job = jobq.claim(db, "w1")
    jobq.complete(db, job["id"], "w1", {})
    c, created_c = jobq.enqueue(db, "analyze_video", {"video_id": "v1"}, 1, dedupe_key="analyze:1:v1")
    assert created_c and c != a  # 완료 후 재제출은 허용 (재시도 버튼)
    d1, n1 = jobq.enqueue(db, "scheduled_stock_fetch", {}, dedupe_key="stocks:2026-12-15", once=True)
    jobq.complete(db, jobq.claim(db, "w1", types=["scheduled_stock_fetch"])["id"], "w1", {})
    d2, n2 = jobq.enqueue(db, "scheduled_stock_fetch", {}, dedupe_key="stocks:2026-12-15", once=True)
    assert n1 and not n2 and d1 == d2


def test_concurrent_claims_are_exclusive(env):
    db = env.db_path
    for i in range(30):
        jobq.enqueue(db, "noop", {"i": i}, 1)
    claimed: list[int] = []
    lock = threading.Lock()

    def claimer(name):
        while True:
            j = jobq.claim(db, name, lease_s=60)
            if not j:
                return
            with lock:
                claimed.append(j["id"])

    ts = [threading.Thread(target=claimer, args=(f"w{i}",)) for i in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(claimed) == sorted(set(claimed)) and len(claimed) == 30


def test_expired_lease_is_reclaimed_and_stale_worker_is_fenced(env):
    db = env.db_path
    jid, _ = jobq.enqueue(db, "noop", {}, 1)
    j1 = jobq.claim(db, "A", lease_s=0.05)
    assert jobq.claim(db, "B", lease_s=60) is None  # 리스 유효 중
    time.sleep(0.1)
    j2 = jobq.claim(db, "B", lease_s=60)
    assert j2["id"] == j1["id"] == jid and j2["attempts"] == 2
    assert jobq.complete(db, jid, "A", {"stale": True}) is False  # 늦은 워커 쓰기 무시
    with pytest.raises(jobq.LeaseLost):
        jobq.checkpoint(db, jid, "A", {"x": 1})
    assert jobq.complete(db, jid, "B", {"ok": True}) is True
    assert jobq.heartbeat(db, jid, "B") is False  # 완료 후 하트비트 불가


def test_retry_classification_and_backoff(env):
    db = env.db_path
    jid, _ = jobq.enqueue(db, "noop", {}, 1, max_attempts=2)
    j = jobq.claim(db, "w")
    assert jobq.fail(db, jid, "w", "429 Resource exhausted", retryable=True, base_backoff_s=0.0) == "queued"
    j = jobq.claim(db, "w")
    assert j and j["attempts"] == 2
    assert jobq.fail(db, jid, "w", "429 again", retryable=True) == "error"  # 시도 소진
    k, _ = jobq.enqueue(db, "noop", {}, 1)
    jobq.claim(db, "w")
    assert jobq.fail(db, k, "w", "자막 없음", retryable=False) == "error"
    assert pipeline.is_transient(Exception("503 UNAVAILABLE"))
    assert pipeline.is_transient(Exception("자막 추출 중 오류 발생: 429 Too Many Requests"))
    assert not pipeline.is_transient(ValueError("Qwen API Key 필요"))
    assert not pipeline.is_transient(Exception("사용 가능한 자막이 없습니다."))


# ---------------------------------------------------------------- 분석 파이프라인
def _analyze(env, vid="vid00000001", **payload):
    jid, created = jobq.enqueue(env.db_path, "analyze_video",
                                {"video_id": vid, "model_option": "flash-lite", "channel_title": "채널",
                                 "published_at": "2026-12-14T00:00:00Z", **payload},
                                user_id=1, dedupe_key=f"analyze:1:{vid}")
    return jid


def test_analyze_video_end_to_end_saves_exactly_once(env, monkeypatch):
    _no_throttle(monkeypatch)
    db = env.db_path
    jid = _analyze(env)
    Worker(env, 1).drain(timeout=30)
    job = jobq.get_job(db, 1, jid)
    assert job["status"] == "done", job
    iid = job["result"]["insight_id"]
    row = sqlite3.connect(db).execute(
        "SELECT video_id, video_url, user_id, published_at, channel_title, model_name, category FROM insights WHERE id=?",
        (iid,)).fetchone()
    assert row == ("vid00000001", "https://www.youtube.com/watch?v=vid00000001", 1, "2026-12-14T00:00:00Z", "채널",
                   "gemini-3.5-flash-lite", row[6])
    assert _count(db, "SELECT COUNT(*) FROM insights_fts WHERE insights_fts MATCH '\"알상무\"'") == 1
    assert chroma.has_insight_doc(iid, "vid00000001")
    meta = chroma.collection().get(ids=[chroma.doc_id(iid, "vid00000001")])["metadatas"][0]
    assert meta == {"video_id": "vid00000001", "title": job["result"]["title"],
                    "video_url": "https://www.youtube.com/watch?v=vid00000001",
                    "created_at": "2026-12-14T00:00:00Z", "user_id": 1, "category": row[6]}
    assert llm_mock.count("genai.generate_content") == 1
    assert _count(db, "SELECT wiki_extracted FROM insights WHERE id=?", (iid,)) == 1


def test_resume_after_crash_does_not_call_llm_again(env, monkeypatch):
    """LLM 결과 체크포인트 이후 저장 단계에서 크래시 → 재시도 시 Gemini 재호출 없이 1회만 저장"""
    _no_throttle(monkeypatch)
    db = env.db_path
    jid = _analyze(env)
    real_tx = pipeline.transaction
    crashed = {"n": 0}

    def flaky_tx(path, *a, **k):
        if crashed["n"] == 0:
            crashed["n"] += 1
            raise sqlite3.OperationalError("database is locked")  # 일시적 오류
        return real_tx(path, *a, **k)

    monkeypatch.setattr(pipeline, "transaction", flaky_tx)
    monkeypatch.setattr(jobq, "fail", lambda *a, **k: _fail_no_backoff(*a, **k))
    Worker(env, 1).drain(timeout=30)
    job = jobq.get_job(db, 1, jid)
    assert job["status"] == "done" and job["attempts"] == 2
    assert llm_mock.count("genai.generate_content") == 1
    assert llm_mock.count("transcript.list") == 1
    assert _count(db, "SELECT COUNT(*) FROM insights WHERE video_id='vid00000001'") == 1


_orig_fail = jobq.fail


def _fail_no_backoff(db, job_id, worker_id, error, retryable, base_backoff_s=0.0):
    return _orig_fail(db, job_id, worker_id, error, retryable, base_backoff_s=0.0)


def test_chroma_failure_does_not_fail_analysis_and_is_retried(env, monkeypatch):
    _no_throttle(monkeypatch)
    db = env.db_path
    calls = {"n": 0}
    real = chroma.upsert_insight_doc

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionError("chroma 503")
        return real(*a, **k)

    monkeypatch.setattr(chroma, "upsert_insight_doc", flaky)
    jid = _analyze(env)
    Worker(env, 1).drain(timeout=30)
    job = jobq.get_job(db, 1, jid)
    iid = job["result"]["insight_id"]
    assert job["status"] == "done" and job["result"]["warnings"]
    assert jobq.list_jobs(db, 1)[0]["type"] == "index_insight"
    assert chroma.has_insight_doc(iid, "vid00000001")
    assert _count(db, "SELECT COUNT(*) FROM insights") == 1


def test_parallel_worker_with_duplicate_submissions(env, monkeypatch):
    _no_throttle(monkeypatch)
    monkeypatch.setenv("MOCK_LLM_LATENCY_MS", "50")
    db = env.db_path
    vids = [f"vid{i:08d}" for i in range(6)]
    for v in vids + vids:  # 중복 제출
        _analyze(env, v)
    w = Worker(env, 3)
    w.start()
    deadline = time.time() + 60
    while time.time() < deadline and jobq.list_jobs(db, 1, active_only=True):
        time.sleep(0.1)
    w.shutdown()
    assert _count(db, "SELECT COUNT(*) FROM jobs WHERE type='analyze_video'") == 6
    assert _count(db, "SELECT COUNT(DISTINCT video_id) FROM insights") == 6
    assert _count(db, "SELECT COUNT(*) FROM insights") == 6
    assert llm_mock.count("genai.generate_content") == 6


# ---------------------------------------------------------------- 재분석·삭제 (운영 사본)
@pytest.mark.slow
def test_reanalyze_and_delete_keep_indexes_consistent(prod_copy_rw, tmp_path, monkeypatch):
    settings = build_settings({"APP_ENV": "test", "INSIGHT_DB_PATH": str(prod_copy_rw),
                               "CHROMA_PATH": str(tmp_path / "chroma"), "LLM_MODE": "mock"})
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    llm_mock.install()
    llm_mock.reset_calls()
    chroma.configure(settings)
    from backend.services import insights, transcript_core
    monkeypatch.setattr(transcript_core, "DB_PATH", prod_copy_rw)
    db = prod_copy_rw
    target = insights.list_insights(db, 1, limit=1)[0]
    jid, _ = jobq.enqueue(db, "reanalyze", {"insight_id": target["id"], "model_option": "flash"}, user_id=1)
    Worker(settings, 1).drain(timeout=60)
    job = jobq.get_job(db, 1, jid)
    assert job["status"] == "done", job
    assert llm_mock.count("transcript.list") == 0  # 자막은 DB 캐시 사용
    row = sqlite3.connect(db).execute("SELECT model_name, analysis_result FROM insights WHERE id=?", (target["id"],)).fetchone()
    assert row[0] == "gemini-3.8-flash" and row[1] == llm_mock.fixture_report()
    conn = sqlite3.connect(db, isolation_level=None)  # autocommit: 검사용 INSERT가 쓰기 락을 잡지 않도록
    conn.execute("INSERT INTO insights_fts(insights_fts, rank) VALUES('integrity-check', 1)")  # 콘텐츠 대비 정합
    assert chroma.has_insight_doc(target["id"], target["video_id"])

    deleted = insights.delete_insight(db, 1, target["id"])
    jobq.enqueue(db, "delete_index", {"insight_id": deleted["id"], "video_id": deleted["video_id"]}, user_id=1)
    Worker(settings, 1).drain(timeout=30)
    assert not chroma.has_insight_doc(target["id"], target["video_id"])
    conn.execute("INSERT INTO insights_fts(insights_fts, rank) VALUES('integrity-check', 1)")
    chroma.configure(build_settings({"APP_ENV": "test"}))


@pytest.mark.slow
def test_fts_rebuild_migration_restores_content_consistency(prod_copy_pristine, prod_copy_migrated):
    pristine = sqlite3.connect(prod_copy_pristine, isolation_level=None)
    with pytest.raises(sqlite3.DatabaseError):  # 레거시 운영 데이터는 불일치 상태
        pristine.execute("INSERT INTO insights_fts(insights_fts, rank) VALUES('integrity-check', 1)")
    conn = sqlite3.connect(prod_copy_migrated, isolation_level=None)
    for t in ("insights_fts", "claims_fts", "entities_fts"):
        conn.execute(f"INSERT INTO {t}({t}, rank) VALUES('integrity-check', 1)")
    assert conn.execute("SELECT COUNT(*) FROM insights_fts_docsize").fetchone()[0] == \
        conn.execute("SELECT COUNT(*) FROM insights").fetchone()[0]


# ---------------------------------------------------------------- 주식 스케줄
def test_scheduled_stock_fetch_once_per_day_into_each_stock(env, monkeypatch):
    db = env.db_path
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO stocks (id, symbol, name, user_id, stock_type) VALUES (10, '005930', '삼성전자', 1, 'DAILY')")
    conn.execute("INSERT INTO stocks (id, symbol, name, user_id, stock_type) VALUES (11, '000660', 'SK하이닉스', 1, 'DAILY')")
    conn.commit()
    from backend.services import market_fetch_core
    monkeypatch.setattr(market_fetch_core, "fetch_stock_data", lambda sym, pages=1: (
        "이름", [{"date": "2026-12-15", "open": 1, "high": 2, "low": 1, "close": 2, "volume": 10}]))
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: None)
    w = Worker(env, 1)
    monday = datetime(2026, 12, 14, 18, 0)
    a = w.enqueue_daily_stock_fetch(monday)
    b = w.enqueue_daily_stock_fetch(monday)
    assert a == b and w.enqueue_daily_stock_fetch(datetime(2026, 12, 19, 18, 0)) is None  # 토요일
    w.drain(timeout=30)
    assert {r[0] for r in conn.execute("SELECT stock_id FROM daily_prices")} == {10, 11}
    assert _count(db, "SELECT COUNT(*) FROM stocks WHERE user_id IS NULL") == 0  # 레거시 버그 재현 안 함


# ---------------------------------------------------------------- Chroma 진입점 리다이렉트
@pytest.mark.slow
def test_frozen_vector_search_uses_shared_client(chroma_copy, prod_copy_migrated, monkeypatch):
    import chromadb

    import retrieval

    settings = build_settings({"APP_ENV": "test", "INSIGHT_DB_PATH": str(prod_copy_migrated),
                               "CHROMA_PATH": str(chroma_copy), "LLM_MODE": "mock"})
    llm_mock.install()
    original = chromadb.PersistentClient
    created = {"n": 0}

    class Counting:
        def __new__(cls, *a, **k):
            created["n"] += 1
            return original(*a, **k)

    monkeypatch.setattr(chroma, "_OriginalPersistentClient", Counting)
    chroma.configure(settings)
    chroma.install_client_redirect(settings)
    try:
        for _ in range(3):
            res = retrieval.search_vector(str(prod_copy_migrated), str(chroma_copy), "반도체 전망", 1, "k", limit=5)
            assert len(res) == 5
        assert created["n"] == 1  # 3회 검색에 클라이언트 1개 공유
    finally:
        chromadb.PersistentClient = original
        chroma.configure(build_settings({"APP_ENV": "test"}))


# ---------------------------------------------------------------- Chroma 서버 모드: 프로세스 간 동시 쓰기
_WRITER = r'''
import sys, random
from backend.core import chroma
from backend.core.config import build_settings
s = build_settings({"APP_ENV": "test", "CHROMA_HOST": "127.0.0.1", "CHROMA_PORT": sys.argv[1]})
chroma.configure(s)
tag = sys.argv[2]
for i in range(40):
    vec = [random.random() for _ in range(8)]
    chroma.upsert_insight_doc(i, f"{tag}", vec, f"doc {tag} {i}", {"user_id": 1, "video_id": tag})
    chroma.upsert_insight_doc(i, f"{tag}", vec, f"doc {tag} {i} v2", {"user_id": 1, "video_id": tag})  # 재시도 모사
print("ok")
'''


@pytest.mark.slow
def test_chroma_server_mode_concurrent_writers_from_two_processes(tmp_path):
    import os
    import shutil
    import socket
    import subprocess
    import sys

    exe = Path(sys.executable).with_name("chroma.exe" if os.name == "nt" else "chroma")
    if not exe.exists():
        pytest.skip("chroma CLI 없음")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    srv = subprocess.Popen([str(exe), "run", "--path", str(tmp_path / "srv"), "--host", "127.0.0.1", "--port", str(port)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        import chromadb
        deadline = time.time() + 30
        while True:
            try:
                client = chromadb.HttpClient(host="127.0.0.1", port=port)
                client.heartbeat()
                break
            except Exception:
                if time.time() > deadline:
                    raise
                time.sleep(0.3)
        script = tmp_path / "writer.py"
        script.write_text(_WRITER, encoding="utf-8")
        env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2]), "PYTHONUTF8": "1"}
        procs = [subprocess.Popen([sys.executable, str(script), str(port), tag], env=env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for tag in ("A", "B")]
        outs = [p.communicate(timeout=120) for p in procs]
        assert all(p.returncode == 0 for p in procs), outs
        col = client.get_collection(chroma.COLLECTION)
        assert col.count() == 80  # 두 프로세스 × 40개, upsert 재시도로 중복 없음
        docs = col.get(ids=[chroma.doc_id(0, "A"), chroma.doc_id(39, "B")])["documents"]
        assert sorted(docs) == ["doc A 0 v2", "doc B 39 v2"]
    finally:
        srv.terminate()
        srv.wait(timeout=30)
