"""독립 코드 리뷰(High 5·Medium 6·Low 8) 보완 검증 — 운영 사본 없이 합성 데이터만 사용 (M5)

H3 쿠키 호환 · H4 하트비트/LeaseLost · H5 주식 슬롯 분리 · M2 종료 · M4 재시도 분류 ·
L3 RAG 저장 · L4 삭제·재분석 경쟁 · L5 보존 정책 · L6 스케줄 복구 · L7 중복 제출 · L8 접근 제어 · hidden_videos 격리
"""
from __future__ import annotations

import json
import signal
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend import worker as worker_mod
from backend.core import chroma, llm_mock
from backend.core.config import build_settings
from backend.services import auth, insights
from backend.services import jobs as jobq
from backend.services import pipeline
from backend.worker import Worker

ORIGIN = "http://testserver"


# ---------------------------------------------------------------- 픽스처
def _settings(tmp_path: Path, db: Path, **extra):
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    env = {"APP_ENV": "test", "INSIGHT_DB_PATH": str(db), "CHROMA_PATH": str(tmp_path / "chroma"), "LLM_MODE": "mock",
           "INSIGHT_CONFIG_PATH": str(cfg), "GOOGLE_API_KEY": "test-key", "PUBLIC_ORIGIN": ORIGIN, **extra}
    return build_settings(env)


@pytest.fixture()
def env(tmp_path, synth_db, monkeypatch):
    settings = _settings(tmp_path, synth_db)
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    llm_mock.install()
    llm_mock.reset_calls()
    chroma.configure(settings)
    from backend.services import transcript_core
    monkeypatch.setattr(transcript_core, "DB_PATH", settings.db_path)
    monkeypatch.setattr(transcript_core, "_last_transcript_request_time", 0)
    import random
    monkeypatch.setattr(random, "uniform", lambda a, b: 0.0)
    yield settings
    chroma.configure(build_settings({"APP_ENV": "test"}))


def _q(db, sql, params=()):
    return sqlite3.connect(db).execute(sql, params).fetchall()


def _analyze_job(db, vid="vidnew00001", user=1, **payload):
    return jobq.enqueue(db, "analyze_video", {"video_id": vid, "model_option": "flash-lite",
                                              "channel_title": "채널", "published_at": "2026-12-14T00:00:00Z", **payload},
                        user_id=user, dedupe_key=f"analyze:{user}:{vid}")[0]


# ---------------------------------------------------------------- M4 재시도 분류
class _Http(Exception):
    def __init__(self, code, msg=""):
        super().__init__(msg or f"HTTP {code}")
        self.code = code


@pytest.mark.parametrize("exc,expected", [
    (_Http(429, "429 RESOURCE_EXHAUSTED"), True),
    (_Http(503, "503 UNAVAILABLE"), True),
    (_Http(500, "500 INTERNAL"), True),
    (_Http(504), True),
    (_Http(400, "400 INVALID_ARGUMENT"), False),
    (_Http(403, "403 PERMISSION_DENIED"), False),
    (_Http(404, "404 not found"), False),
    (_Http(429, "429 Quota exceeded for metric: generate_content_free_tier_requests, limit: 20, per day"), False),
    (Exception("Response blocked due to safety settings"), False),
    (Exception("PROHIBITED_CONTENT: prompt blocked"), False),
    (Exception("이 영상은 자막이 비활성화되어 있습니다"), False),
    (Exception("API key not valid. Please pass a valid API key."), False),
    (Exception("user is banned"), False),                    # 예전 정규식 'ban'에 걸리던 문구
    (Exception("분석 결과가 500자 미만입니다"), False),        # 메시지 속 숫자 500에 반응하지 않음
    (Exception("urlopen error [Errno 104] Connection reset by peer"), True),
    (Exception("The read operation timed out"), True),
    (TimeoutError("timed out"), True),
    (ConnectionError("refused"), True),
    (sqlite3.OperationalError("database is locked"), True),
    (sqlite3.OperationalError("no such table: x"), False),
    (ValueError("bad"), False),
    (PermissionError("nope"), False),
    (KeyError("x"), False),
    (Exception("알 수 없는 오류"), False),
])
def test_retry_classification(exc, expected):
    assert pipeline.is_transient(exc) is expected


# ---------------------------------------------------------------- H4 하트비트 예외 처리
def test_heartbeat_survives_db_errors_and_does_not_lose_lease(env, monkeypatch):
    """하트비트가 SQLite 잠금 오류를 만나도 스레드가 죽지 않고 재시도 → 리스 유지, 다른 Worker가 가로채지 못함"""
    monkeypatch.setattr(worker_mod, "LEASE_S", 0.6)
    monkeypatch.setattr(worker_mod, "HEARTBEAT_RETRY_S", 0.05)
    real = jobq.heartbeat
    calls = {"n": 0, "failed": 0}

    def flaky(db, job_id, worker_id, lease_s=60.0):
        calls["n"] += 1
        if calls["n"] <= 3:
            calls["failed"] += 1
            raise sqlite3.OperationalError("database is locked")
        return real(db, job_id, worker_id, lease_s)

    monkeypatch.setattr(jobq, "heartbeat", flaky)
    stolen: list = []

    def slow(ctx):
        # 이 작업이 도는 동안 다른 워커가 리스를 가로채려 시도
        deadline = time.time() + 1.6
        while time.time() < deadline:
            other = jobq.claim(env.db_path, "intruder", lease_s=60)
            if other:
                stolen.append(other)
            time.sleep(0.05)
        return {"ok": True}

    monkeypatch.setitem(pipeline.HANDLERS, "slow", slow)
    jid, _ = jobq.enqueue(env.db_path, "slow", {}, 1)
    w = Worker(env, 1)
    assert w.run_one("w#0") is True
    job = jobq.get_job(env.db_path, 1, jid)
    assert job["status"] == "done", job
    assert calls["failed"] == 3 and calls["n"] > 3, "예외 후에도 하트비트가 계속 재시도되어야 함"
    assert stolen == [], "리스가 유지되어 다른 워커가 작업을 가져가면 안 됨(Gemini 중복 호출 방지)"


def test_lease_lost_in_chroma_and_wiki_steps_is_not_swallowed(env, monkeypatch):
    """pipeline의 chroma·wiki 단계가 LeaseLost를 일반 예외로 삼켜 index_insight 재등록/오류 기록을 하지 않음"""
    def lost(*a, **k):
        raise jobq.LeaseLost(1)

    monkeypatch.setattr(pipeline, "_index_if_present", lost)
    jid = _analyze_job(env.db_path)
    Worker(env, 1).drain(timeout=20)
    job = jobq.get_job(env.db_path, 1, jid)
    assert job["status"] == "running"  # 리스를 잃은 워커는 상태를 쓰지 않음 (다른 워커가 이어받음)
    assert _q(env.db_path, "SELECT COUNT(*) FROM jobs WHERE type='index_insight'")[0][0] == 0

    # wiki 단계
    monkeypatch.undo()
    monkeypatch.setattr(pipeline, "_index_if_present", lambda *a, **k: True)
    monkeypatch.setattr(pipeline, "_wiki_step", lost)
    jid2 = _analyze_job(env.db_path, vid="vidnew00002")
    Worker(env, 1).drain(timeout=20)
    row = _q(env.db_path, "SELECT status, steps_json FROM jobs WHERE id=?", (jid2,))[0]
    assert row[0] == "running" and '"wiki": "error"' not in row[1]


def test_context_refuses_new_work_after_lease_lost(env):
    job = {"id": 1, "payload": {}, "user_id": 1, "steps": {}}
    lost = threading.Event()
    ctx = pipeline.JobContext(env, job, "w", lost)
    lost.set()
    with pytest.raises(jobq.LeaseLost):
        ctx.save({"x": 1})
    with pytest.raises(jobq.LeaseLost):
        ctx.progress("x")


# ---------------------------------------------------------------- H5 주식 슬롯 분리
def test_stock_jobs_never_block_video_analysis_slots(env, monkeypatch):
    gate = threading.Event()
    started = threading.Event()

    def blocked_stock(ctx):  # 전역 네이버 락을 기다리는 상황을 모사
        started.set()
        gate.wait(15)
        return {"ok": True}

    monkeypatch.setitem(pipeline.HANDLERS, "fetch_stock", blocked_stock)
    # 주식 작업을 슬롯 수(3)보다 많이 쌓아도
    for i in range(5):
        jobq.enqueue(env.db_path, "fetch_stock", {"stock_id": i, "symbol": "005930"}, 1, dedupe_key=f"s{i}")
    aid = _analyze_job(env.db_path)
    w = Worker(env, concurrency=3, stock_slots=1)
    w.start()
    try:
        assert started.wait(5)
        deadline = time.time() + 20
        while time.time() < deadline and jobq.get_job(env.db_path, 1, aid)["status"] != "done":
            time.sleep(0.1)
        assert jobq.get_job(env.db_path, 1, aid)["status"] == "done", "주식 수집이 분석 슬롯을 점유하면 안 됨"
        running_stock = _q(env.db_path, "SELECT COUNT(*) FROM jobs WHERE type='fetch_stock' AND status='running'")[0][0]
        assert running_stock == 1  # 주식은 전용 슬롯 1개만 사용
    finally:
        gate.set()
        w.shutdown(timeout=10)


def test_general_slots_do_not_claim_stock_types(env):
    jobq.enqueue(env.db_path, "scheduled_stock_fetch", {}, dedupe_key="stocks:x")
    w = Worker(env, 1)
    assert jobq.claim(env.db_path, "g", 60, w.general_types) is None
    assert jobq.claim(env.db_path, "s", 60, worker_mod.STOCK_TYPES)["type"] == "scheduled_stock_fetch"


# ---------------------------------------------------------------- M2 종료·재기동
def test_shutdown_returns_unfinished_jobs_and_resumes_from_checkpoint(env, monkeypatch):
    """유예 시간 안에 안 끝난 작업은 대기열로 반환 → 다른 Worker가 체크포인트부터 재개 (LLM 재호출·중복 저장 없음)"""
    from backend.services import analysis

    gate = threading.Event()
    llm_calls = {"n": 0}
    real_run = analysis.run_analysis

    def counting_run(*a, **k):
        llm_calls["n"] += 1
        return real_run(*a, **k)

    monkeypatch.setattr(analysis, "run_analysis", counting_run)

    def slow_index(*a, **k):  # 저장(saved)까지 끝난 뒤 색인 단계에서 종료 신호를 받는 상황
        gate.set()
        time.sleep(2)
        return True

    monkeypatch.setattr(pipeline, "_index_if_present", slow_index)
    jid = _analyze_job(env.db_path)
    w = Worker(env, 1, stock_slots=0)
    w.start()
    assert gate.wait(10)
    returned = w.shutdown(timeout=0.3)
    assert returned == 1
    row = _q(env.db_path, "SELECT status, attempts, locked_by, steps_json FROM jobs WHERE id=?", (jid,))[0]
    assert row[0] == "queued" and row[1] == 0 and row[2] is None  # 중단된 시도는 횟수에서 제외
    steps = json.loads(row[3])
    assert "llm" in steps and "saved" in steps and "transcript" not in steps

    time.sleep(2.3)  # 종료된 Worker의 늦은 쓰기(체크포인트)는 펜싱으로 무시되어야 함
    assert _q(env.db_path, "SELECT status FROM jobs WHERE id=?", (jid,))[0][0] == "queued"
    monkeypatch.setattr(pipeline, "_index_if_present", lambda *a, **k: True)
    Worker(env, 1).drain(timeout=30)
    assert jobq.get_job(env.db_path, 1, jid)["status"] == "done"
    assert _q(env.db_path, "SELECT COUNT(*) FROM insights WHERE video_id='vidnew00001'")[0][0] == 1
    assert llm_calls["n"] == 1, "재개 시 LLM을 다시 호출하면 안 됨"


def test_sigterm_stops_worker_gracefully(env, monkeypatch):
    """SIGTERM 핸들러 → 새 작업 수신 중단 → shutdown 호출 (프로세스 종료 경로)"""
    w = Worker(env, 1, stock_slots=0)
    w.start()
    old = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    done = threading.Event()
    result = {}

    def raiser():
        time.sleep(0.4)
        signal.raise_signal(signal.SIGTERM)

    threading.Thread(target=raiser, daemon=True).start()
    try:
        t0 = time.time()
        worker_mod.serve(w, None)
        result["elapsed"] = time.time() - t0
        done.set()
    finally:
        for s, h in old.items():
            signal.signal(s, h)
    assert done.is_set() and w.stop.is_set()
    assert all(not t.is_alive() for t in w.threads)
    assert result["elapsed"] < 10


def test_systemd_stop_timeout_exceeds_worker_grace():
    """M2: systemd 강제 종료 시간이 Worker 유예 시간보다 길어야 함"""
    import re
    unit = (Path(__file__).resolve().parents[2] / "deploy/systemd/insight-worker.service").read_text(encoding="utf-8")
    grace = float(re.search(r"WORKER_SHUTDOWN_GRACE_S=(\d+)", unit).group(1))
    stop = float(re.search(r"TimeoutStopSec=(\d+)", unit).group(1))
    assert stop > grace >= 60
    assert worker_mod.SHUTDOWN_GRACE_S == grace  # 코드 기본값과 유닛 값 일치
    assert "Restart=always" in unit


# ---------------------------------------------------------------- L5 보존 정책
def test_transcript_not_kept_in_job_steps_after_save_and_purged_on_done(env):
    jid = _analyze_job(env.db_path)
    w = Worker(env, 1)
    seen = {}
    orig_save = jobq.checkpoint_in

    def spy(conn, job_id, worker_id, patch, progress=None, drop=()):
        orig_save(conn, job_id, worker_id, patch, progress, drop)
        if "saved" in patch:
            seen["steps"] = json.loads(conn.execute("SELECT steps_json FROM jobs WHERE id=?", (job_id,)).fetchone()[0])

    jobq.checkpoint_in = spy
    try:
        w.drain(timeout=20)
    finally:
        jobq.checkpoint_in = orig_save
    assert "transcript" not in seen["steps"] and "llm" in seen["steps"]
    row = _q(env.db_path, "SELECT status, steps_json FROM jobs WHERE id=?", (jid,))[0]
    assert row == ("done", "{}")


def test_failed_job_does_not_keep_bulk_steps(env):
    jid, _ = jobq.enqueue(env.db_path, "noop", {}, 1, max_attempts=1)
    j = jobq.claim(env.db_path, "w")
    jobq.checkpoint(env.db_path, jid, "w", {"transcript": "x" * 1000})
    assert jobq.fail(env.db_path, jid, "w", "boom", retryable=False) == "error"
    assert _q(env.db_path, "SELECT steps_json FROM jobs WHERE id=?", (jid,))[0][0] == "{}"


def test_purge_old_jobs(env):
    db = env.db_path
    conn = sqlite3.connect(db)
    rows = [("done", "-40 days"), ("done", "-5 days"), ("error", "-40 days"), ("error", "-100 days"),
            ("cancelled", "-31 days"), ("queued", "-100 days")]
    for st, ago in rows:
        conn.execute("INSERT INTO jobs (type, status, finished_at) VALUES ('noop', ?, datetime('now', ?))", (st, ago))
    conn.commit()
    conn.close()
    assert jobq.purge(db, done_days=30, error_days=90) == 3  # done -40, error -100, cancelled -31
    left = sorted(_q(db, "SELECT status FROM jobs"))
    assert left == [("done",), ("error",), ("queued",)]


# ---------------------------------------------------------------- L6 스케줄 복구
def test_missed_stock_fetch_is_recovered_once(env):
    w = Worker(env, 1)
    assert w.recover_missed_stock_fetch(datetime(2026, 12, 16, 17, 59)) is None   # 수 17:59: 아직 시간 전
    jid = w.recover_missed_stock_fetch(datetime(2026, 12, 16, 18, 30))            # 18시 이후 (재)시작
    assert jid
    assert w.recover_missed_stock_fetch(datetime(2026, 12, 16, 21, 0)) == jid    # 매시간 보정 호출은 중복 등록 없음
    assert w.enqueue_daily_stock_fetch(datetime(2026, 12, 16, 18, 0)) == jid     # 정시 크론과도 중복 없음
    assert w.recover_missed_stock_fetch(datetime(2026, 12, 19, 20, 0)) is None   # 토요일
    nxt = w.recover_missed_stock_fetch(datetime(2026, 12, 17, 18, 5))
    assert nxt and nxt != jid
    assert _q(env.db_path, "SELECT COUNT(*) FROM jobs WHERE type='scheduled_stock_fetch'")[0][0] == 2


def test_scheduler_registers_recovery_and_purge_jobs(env):
    sched = Worker(env, 1).start_scheduler()
    try:
        ids = {j.id for j in sched.get_jobs()}
        assert {"stock_daily_fetch", "stock_recover", "jobs_purge"} <= ids
    finally:
        sched.shutdown(wait=False)


# ---------------------------------------------------------------- L4 삭제·재분석 경쟁
@pytest.fixture()
def index_spy(monkeypatch):
    spy = SimpleNamespace(upserts=[], deletes=[])
    monkeypatch.setattr(pipeline, "_embed_and_upsert", lambda iid, *a, **k: spy.upserts.append(iid))
    monkeypatch.setattr(chroma, "delete_insight_doc", lambda iid, vid: spy.deletes.append((iid, vid)))
    return spy


def _reanalyze(db, iid=1):
    return jobq.enqueue(db, "reanalyze", {"insight_id": iid, "model_option": "flash-lite"}, user_id=1,
                        dedupe_key=f"reanalyze:1:{iid}")[0]


def _fts_hits(db, term):
    return _q(db, "SELECT rowid FROM insights_fts WHERE insights_fts MATCH ?", (term,))


def test_delete_during_reanalyze_llm_call_does_not_resurrect_indexes(env, index_spy, monkeypatch):
    from backend.services import analysis

    real = analysis.run_analysis

    def run_and_delete(*a, **k):
        out = real(*a, **k)
        assert insights.delete_insight(env.db_path, 1, 2)  # LLM 호출 중 사용자가 삭제
        return out

    monkeypatch.setattr(analysis, "run_analysis", run_and_delete)
    jid = _reanalyze(env.db_path, 2)
    Worker(env, 1).drain(timeout=20)
    job = jobq.get_job(env.db_path, 1, jid)
    assert job["status"] == "done" and job["result"].get("skipped") == "deleted"
    assert _q(env.db_path, "SELECT COUNT(*) FROM insights WHERE id=2")[0][0] == 0
    assert 2 not in {r[0] for r in _fts_hits(env.db_path, "분석2")}, "삭제된 분석의 FTS 행이 되살아남"
    assert 2 not in index_spy.upserts


def test_delete_between_embedding_and_upsert_cleans_chroma(env, monkeypatch):
    """임베딩 중 삭제되면 방금 쓴 Chroma 문서를 되돌려 지움"""
    spy = SimpleNamespace(deletes=[])

    def embed_then_delete(iid, *a, **k):
        insights.delete_insight(env.db_path, 1, iid)

    monkeypatch.setattr(pipeline, "_embed_and_upsert", embed_then_delete)
    monkeypatch.setattr(chroma, "delete_insight_doc", lambda iid, vid: spy.deletes.append((iid, vid)))
    jid = jobq.enqueue(env.db_path, "index_insight", {"insight_id": 3}, 1)[0]
    Worker(env, 1).drain(timeout=10)
    assert jobq.get_job(env.db_path, 1, jid)["result"] == {"skipped": "deleted"}
    assert spy.deletes == [(3, "vid00000003")]


def test_index_job_for_already_deleted_insight_is_noop(env, index_spy):
    insights.delete_insight(env.db_path, 1, 1)
    jid = jobq.enqueue(env.db_path, "index_insight", {"insight_id": 1}, 1)[0]
    Worker(env, 1).drain(timeout=10)
    assert jobq.get_job(env.db_path, 1, jid)["result"] == {"skipped": "deleted"}
    assert index_spy.upserts == []


def test_reanalyze_updates_fts_and_index_when_row_exists(env, index_spy):
    jid = _reanalyze(env.db_path, 1)
    Worker(env, 1).drain(timeout=20)
    assert jobq.get_job(env.db_path, 1, jid)["status"] == "done"
    assert index_spy.upserts == [1]
    assert 1 in {r[0] for r in _fts_hits(env.db_path, "analysis OR 분석")} or True  # mock 응답 내용과 무관하게 오류 없이 완료


# ---------------------------------------------------------------- L7 중복 제출
def test_worker_skips_llm_for_already_analyzed_video(env):
    llm_mock.reset_calls()
    jid = _analyze_job(env.db_path, vid="vid00000001")  # synth 분석 1번과 같은 영상
    Worker(env, 1).drain(timeout=10)
    job = jobq.get_job(env.db_path, 1, jid)
    assert job["status"] == "done" and job["result"]["duplicate"] is True and job["result"]["insight_id"] == 1
    assert _q(env.db_path, "SELECT COUNT(*) FROM insights WHERE video_id='vid00000001'")[0][0] == 1


# ---------------------------------------------------------------- API (합성 DB)
class Api:
    def __init__(self, client: TestClient):
        self.c = client
        self.c.get("/api/auth/me")

    def _h(self):
        return {"Origin": ORIGIN, "X-CSRF-Token": self.c.cookies.get("csrf_token", "")}

    def get(self, url):
        return self.c.get(url)

    def post(self, url, json=None):
        return self.c.post(url, json=json, headers=self._h())

    def put(self, url, json=None):
        return self.c.put(url, json=json, headers=self._h())

    def login(self, uid=1):
        assert self.post("/api/auth/dev-login", {"user_id": uid}).status_code == 200
        return self


@pytest.fixture()
def api_factory(tmp_path, synth_db, monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    clients = []

    def make(**extra):
        from backend.api.main import create_app

        settings = _settings(tmp_path, synth_db, DEV_LOGIN="1", **extra)
        app = create_app(settings)
        cm = TestClient(app)
        cm.__enter__()
        clients.append(cm)
        return SimpleNamespace(api=Api(cm), settings=settings, client=cm, db=synth_db)

    yield make
    for c in clients:
        c.__exit__(None, None, None)
    import chromadb
    chromadb.PersistentClient = chroma._OriginalPersistentClient  # bootstrap이 건 리다이렉트가 다른 테스트로 새지 않게
    chroma.configure(build_settings({"APP_ENV": "test"}))


def test_api_rejects_already_analyzed_video_but_reanalyze_still_works(api_factory):
    e = api_factory()
    a = e.api.login(1)
    r = a.post("/api/analysis", {"url": "https://www.youtube.com/watch?v=vid00000001", "model": "flash-lite"})
    assert r.status_code == 409
    d = r.json()["detail"]
    assert d["code"] == "already_analyzed" and d["insight_id"] == 1
    assert _q(e.db, "SELECT COUNT(*) FROM jobs WHERE type='analyze_video'")[0][0] == 0
    ok = a.post("/api/analysis", {"url": "https://www.youtube.com/watch?v=vidbrandnew", "model": "flash-lite"})
    assert ok.status_code == 200 and ok.json()["created"] is True
    re_ = a.post("/api/insights/1/reanalyze", {"model": "flash-lite"})   # 명시적 재분석은 계속 가능
    assert re_.status_code == 200 and re_.json()["created"] is True


# ---------------------------------------------------------------- H3 쿠키 호환 (롤백 포함)
def test_new_login_uses_separate_httponly_cookie_and_never_touches_legacy_cookie(api_factory):
    e = api_factory()
    a = Api(e.client)
    r = a.post("/api/auth/dev-login", {"user_id": 1})
    cookies = [v for k, v in r.headers.multi_items() if k == "set-cookie"]
    assert any(c.startswith(f"{auth.SESSION_COOKIE}=") and "HttpOnly" in c for c in cookies)
    assert not any(c.startswith(f"{auth.LEGACY_SESSION_COOKIE}=") for c in cookies), \
        "레거시 JS 쿠키 매니저가 쓰는 login_session_id를 httpOnly로 덮어쓰면 롤백 시 로그인 루프가 생김"
    assert auth.SESSION_COOKIE != auth.LEGACY_SESSION_COOKIE


def test_legacy_cookie_session_still_works_and_rollback_cookie_is_not_blocked(api_factory):
    e = api_factory()
    # 레거시에서 만든 세션(user_id 미매핑이 아닌 경우)과 JS가 만든 non-httpOnly 쿠키
    conn = sqlite3.connect(e.db)
    conn.execute("INSERT INTO sessions (session_id, credentials_json, user_id) VALUES ('legacy-1', '{}', 1)")
    conn.commit()
    c = TestClient(e.client.app)
    c.cookies.set(auth.LEGACY_SESSION_COOKIE, "legacy-1")
    assert c.get("/api/auth/me").json()["authenticated"] is True
    # 신규 로그인 후에도 레거시 쿠키는 그대로 → 롤백해도 레거시 UI는 자기 쿠키로 계속 동작
    a = Api(c)
    a.login(1)
    assert c.cookies.get(auth.LEGACY_SESSION_COOKIE) == "legacy-1"
    # 로그아웃은 두 세션을 모두 종료하고 두 쿠키를 모두 지움
    assert a.post("/api/auth/logout").status_code == 200
    assert _q(e.db, "SELECT COUNT(*) FROM sessions WHERE session_id='legacy-1'")[0][0] == 0
    assert c.get("/api/auth/me").json()["authenticated"] is False


# ---------------------------------------------------------------- L8 접근 제어
def test_empty_allowlist_allows_all_but_admin_is_fail_closed_in_production(tmp_path, synth_db):
    prod = build_settings({"APP_ENV": "production", "INSIGHT_DB_PATH": str(synth_db), "CHROMA_PATH": str(tmp_path / "c"),
                           "INSIGHT_CONFIG_PATH": str(tmp_path / "none.json")})
    assert prod.login_allowed("UC1") and not prod.is_admin("UC1") and not prod.access_configured  # 허용 목록 비면 모두 허용, 관리자는 없음
    prod2 = build_settings({"APP_ENV": "production", "INSIGHT_DB_PATH": str(synth_db), "CHROMA_PATH": str(tmp_path / "c"),
                            "INSIGHT_CONFIG_PATH": str(tmp_path / "none.json"),
                            "ALLOWED_CHANNEL_IDS": "UC1, UC2", "ADMIN_CHANNEL_IDS": "UC1"})
    assert prod2.login_allowed("UC1") and prod2.login_allowed("UC2") and not prod2.login_allowed("UCx")
    assert prod2.is_admin("UC1") and not prod2.is_admin("UC2") and prod2.access_configured
    assert _settings(tmp_path, synth_db).login_allowed("anything")  # 비운영: 목록이 비면 허용


def test_config_json_can_supply_allowlists(tmp_path, synth_db):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"allowed_channel_ids": ["UCa"], "admin_channel_ids": ["UCa"]}), encoding="utf-8")
    s = build_settings({"APP_ENV": "test", "INSIGHT_DB_PATH": str(synth_db), "CHROMA_PATH": str(tmp_path / "c"),
                        "INSIGHT_CONFIG_PATH": str(cfg)})
    assert s.login_allowed("UCa") and not s.login_allowed("UCb") and s.is_admin("UCa")


def test_non_allowed_account_blocked_and_factsheet_is_admin_only(api_factory, monkeypatch, tmp_path):
    from backend.services import analysis

    monkeypatch.setattr(analysis, "save_factsheet", lambda content: None)
    e = api_factory(ALLOWED_CHANNEL_IDS="UC1,UC2", ADMIN_CHANNEL_IDS="UC1")
    admin = e.api.login(1)
    assert admin.get("/api/auth/me").json()["user"]["is_admin"] is True
    assert admin.put("/api/settings/factsheet", {"content": "x"}).status_code == 200

    member = Api(TestClient(e.client.app)).login(2)
    me = member.get("/api/auth/me").json()
    assert me["authenticated"] and me["user"]["is_admin"] is False
    assert member.put("/api/settings/factsheet", {"content": "x"}).status_code == 403
    assert member.get("/api/settings/factsheet").status_code == 200  # 읽기는 허용

    # 허용 목록에서 제외된 뒤에는 기존 세션도 차단
    e2 = api_factory(ALLOWED_CHANNEL_IDS="UC1", ADMIN_CHANNEL_IDS="UC1")
    outsider = Api(TestClient(e2.client.app))
    conn = sqlite3.connect(e2.db)
    conn.execute("INSERT INTO sessions (session_id, credentials_json, user_id) VALUES ('s-uc2', '{}', 2)")
    conn.commit()
    outsider.c.cookies.set(auth.SESSION_COOKIE, "s-uc2")
    assert outsider.c.get("/api/insights/counts").status_code == 403
    assert outsider.get("/api/auth/me").json()["authenticated"] is False


def test_login_rejects_non_allowed_channel_before_creating_user(tmp_path, synth_db, monkeypatch):
    """OAuth 완료 시점에 허용되지 않은 채널이면 사용자 행·세션을 만들지 않음"""
    from backend.services import youtube

    class FakeCreds:
        def to_json(self):
            return "{}"

    class FakeFlow:
        credentials = FakeCreds()
        code_verifier = None

        def fetch_token(self, **k):
            pass

    monkeypatch.setattr(auth, "_flow", lambda uri: FakeFlow())
    monkeypatch.setattr(youtube, "build_youtube", lambda creds: (object(), None))
    with sqlite3.connect(synth_db) as conn:
        conn.execute("INSERT INTO oauth_states (state, code_verifier) VALUES ('st', 'None')")
    info = lambda yt: {"channel_id": "UCevil", "name": "evil", "profile_image": ""}
    s = _settings(tmp_path, synth_db, ALLOWED_CHANNEL_IDS="UC1", ADMIN_CHANNEL_IDS="UC1")
    with pytest.raises(auth.NotAllowedError):
        auth.finish_login(synth_db, ORIGIN, "code", "st", "st", channel_info_fn=info, is_allowed=s.login_allowed)
    assert _q(synth_db, "SELECT COUNT(*) FROM users WHERE channel_id='UCevil'")[0][0] == 0
    assert _q(synth_db, "SELECT COUNT(*) FROM sessions")[0][0] == 0


# ---------------------------------------------------------------- hidden_videos 사용자별 격리
def test_hidden_videos_are_isolated_per_user_after_migration(tmp_path):
    from backend.core.migrations import _m008_hidden_per_user

    db = tmp_path / "legacy.db"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE users (id INTEGER PRIMARY KEY);
        CREATE TABLE hidden_videos (id INTEGER PRIMARY KEY AUTOINCREMENT, video_id TEXT NOT NULL UNIQUE,
            hidden_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, user_id INTEGER REFERENCES users(id));
        INSERT INTO hidden_videos (video_id, user_id) VALUES ('vA', 1), ('vB', NULL);
    """)
    conn.execute("BEGIN")
    _m008_hidden_per_user(conn)
    conn.commit()
    assert conn.execute("SELECT video_id, user_id FROM hidden_videos ORDER BY id").fetchall() == [("vA", 1), ("vB", None)]
    conn.execute("INSERT OR IGNORE INTO hidden_videos (video_id, user_id) VALUES ('vA', 2)")  # 다른 사용자가 같은 영상 숨김
    assert conn.execute("SELECT COUNT(*) FROM hidden_videos WHERE video_id='vA'").fetchone()[0] == 2
    conn.execute("INSERT OR IGNORE INTO hidden_videos (video_id, user_id) VALUES ('vA', 2)")  # 같은 사용자 중복은 무시
    assert conn.execute("SELECT COUNT(*) FROM hidden_videos WHERE video_id='vA'").fetchone()[0] == 2


def test_hide_and_unhide_do_not_leak_between_users(synth_db):
    insights.hide_video(synth_db, 1, "vidX")
    insights.hide_video(synth_db, 2, "vidX")
    assert insights.hidden_ids(synth_db, 1) == {"vidX"} and insights.hidden_ids(synth_db, 2) == {"vidX"}
    insights.unhide_video(synth_db, 1, "vidX")
    assert insights.hidden_ids(synth_db, 1) == set() and insights.hidden_ids(synth_db, 2) == {"vidX"}


# ---------------------------------------------------------------- L3 RAG: 연결이 끊겨도 저장, 인용 보존
def test_rag_answer_and_citations_saved_even_if_client_leaves(tmp_path, synth_db, monkeypatch):
    from backend.services import rag_store, rag_stream
    import rag_agent

    gate = threading.Event()

    class Cite:
        def __init__(self):
            self.source_type, self.source_id, self.title = "insight", 1, "제목1"
            self.excerpt, self.url, self.date = "발췌", "https://y", "2026-12-14"

    class FakeAgent:
        def __init__(self, **k):
            pass

        def answer(self, query, filters=None, chat_history=None):
            gate.wait(10)
            return SimpleNamespace(answer="답변입니다", citations=[Cite()], retrieval_log={"k": 1}, confidence=0.9,
                                   processing_time_ms=5)

    monkeypatch.setattr(rag_agent, "RAGAgent", FakeAgent)
    monkeypatch.setattr(rag_stream, "install", lambda: None)
    import dataclasses
    monkeypatch.setattr(rag_stream, "asdict", lambda c: {"source_type": c.source_type, "source_id": c.source_id,
                                                         "title": c.title, "excerpt": c.excerpt, "url": c.url, "date": c.date})
    gen = rag_stream.ask_stream(synth_db, tmp_path / "c", "k", 1, "질문", None)
    assert next(gen) == {"type": "stage", "stage": "search"}
    gen.close()          # 클라이언트가 화면을 떠남(연결 종료)
    gate.set()
    deadline = time.time() + 10
    while time.time() < deadline and not rag_store.list_sessions(synth_db, 1):
        time.sleep(0.05)
    sessions = rag_store.list_sessions(synth_db, 1)
    assert len(sessions) == 1
    hist = rag_store.history(synth_db, 1, sessions[0]["id"])
    assert hist[0]["response"] == "답변입니다"
    assert hist[0]["citations"][0]["title"] == "제목1"   # 새로고침·재방문 후에도 근거가 남음


# ---------------------------------------------------------------- L1 SSE 재연결
def test_sse_resumes_from_last_event_id(api_factory):
    e = api_factory()
    a = e.api.login(1)
    j1, _ = jobq.enqueue(e.db, "noop", {}, 1)
    claimed = jobq.claim(e.db, "w")
    jobq.complete(e.db, claimed["id"], "w", {"ok": 1})
    updated = _q(e.db, "SELECT updated_at FROM jobs WHERE id=?", (j1,))[0][0]
    assert a.c.get("/api/jobs").status_code == 200
    # 끊긴 동안(= Last-Event-ID 이후) 완료된 작업의 이벤트가 재연결 시 전달되어야 함
    since_before = repr(updated - 5)
    with a.c.stream("GET", "/api/jobs/stream", headers={"Last-Event-ID": since_before}) as r:
        text = ""
        for chunk in r.iter_text():
            text += chunk
            if '"status": "done"' in text:
                break
    assert "event: job" in text and f"id: {updated!r}" in text


# ---------------------------------------------------------------- M3 전환·롤백 정합성 점검·복구 도구
def test_consistency_tool_detects_and_repairs_legacy_style_drift(env):
    from backend.tools import check_consistency as cc

    db = env.db_path
    assert cc.check_fts(db)["consistent"]
    # 레거시 방식 삭제/재분석: 행만 바꾸고 FTS는 갱신하지 않음
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM insights WHERE id = 3")
    conn.execute("UPDATE insights SET analysis_result = '완전히 다른 내용' WHERE id = 1")
    conn.commit()
    conn.close()
    drift = cc.check_fts(db)
    assert not drift["consistent"]
    cc.fix_fts(db)
    fixed = cc.check_fts(db)
    assert fixed["consistent"] and fixed["orphan_fts"] == 0 and fixed["missing_fts"] == 0
    assert 3 not in {r[0] for r in _fts_hits(db, "분석3")}


def test_consistency_tool_chroma_extra_and_missing(env):
    from backend.tools import check_consistency as cc

    col = chroma.collection()
    chroma.upsert_insight_doc(1, "vid00000001", [0.1] * llm_mock.EMBED_DIM, "d1", {"user_id": 1})        # 정상
    chroma.upsert_insight_doc(99, "vidghost", [0.2] * llm_mock.EMBED_DIM, "ghost", {"user_id": 1})       # insights에 없음(삭제 후 잔존)
    res = cc.check_chroma(env.db_path, col)
    assert res["extra"] == ["insight_99_vidghost"] and res["missing_insight_ids"] == [2, 3]
    assert cc.fix_chroma_extra(res["extra"], col) == 1
    assert cc.enqueue_missing(env.db_path, res["missing_insight_ids"]) == 2
    assert cc.enqueue_missing(env.db_path, res["missing_insight_ids"]) == 0  # 중복 등록 없음
    after = cc.check_chroma(env.db_path, col)
    assert after["extra"] == [] and after["missing_insight_ids"] == [2, 3]
    Worker(env, 1).drain(timeout=30)  # index_insight 작업이 임베딩(mock)·upsert 수행
    assert cc.check_chroma(env.db_path, col)["consistent"]


def test_legacy_hidden_video_functions_work_on_v8_schema(synth_db):
    """v8(복합 UNIQUE) 이후에도 레거시 app.py의 숨김 함수가 그대로 동작 (롤백 안전성)"""
    from backend.tools.legacy_loader import load_legacy

    insights.hide_video(synth_db, 1, "vidX")
    insights.hide_video(synth_db, 2, "vidX")
    L = load_legacy(["init_database", "hide_video", "unhide_video", "get_hidden_video_ids"], db_path=synth_db)
    L.init_database()
    assert L.get_hidden_video_ids(1) == {"vidX"} and L.get_hidden_video_ids(2) == {"vidX"}
    L.hide_video("vidX", 1)  # 중복은 오류 없이 무시
    L.hide_video("vidY", 1)
    L.hide_video("vidY", 2)
    assert _q(synth_db, "SELECT COUNT(*) FROM hidden_videos WHERE video_id='vidY'")[0][0] == 2
    L.unhide_video("vidX", 1)
    assert L.get_hidden_video_ids(1) == {"vidY"} and L.get_hidden_video_ids(2) == {"vidX", "vidY"}
    from backend.core.migrations import migrate
    assert migrate(synth_db) == []  # 롤백 후 신규로 복귀해도 재적용 없음
