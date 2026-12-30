"""Step 4: FastAPI — CSRF·Origin, 인증, 사용자 권한(404), 기능 흐름(mock LLM + Worker), RAG 스트리밍 동등성"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.core import chroma, llm_mock
from backend.core.config import build_settings
from backend.services import auth
from backend.services import jobs as jobq
from backend.worker import Worker

ORIGIN = "http://testserver"


class Api:
    """브라우저처럼 동작하는 클라이언트: CSRF 쿠키를 읽어 헤더로 보내고 Origin을 붙임"""

    def __init__(self, client: TestClient):
        self.c = client
        self.c.get("/api/auth/me")  # csrf 쿠키 발급

    def _h(self, extra=None):
        return {"Origin": ORIGIN, "X-CSRF-Token": self.c.cookies.get("csrf_token", ""), **(extra or {})}

    def get(self, url, **kw):
        return self.c.get(url, **kw)

    def post(self, url, json=None, **kw):
        return self.c.post(url, json=json, headers=self._h(kw.pop("headers", None)), **kw)

    def put(self, url, json=None):
        return self.c.put(url, json=json, headers=self._h())

    def delete(self, url):
        return self.c.delete(url, headers=self._h())

    def login(self, user_id=1):
        r = self.post("/api/auth/dev-login", json={"user_id": user_id})
        assert r.status_code == 200, r.text
        return self


@pytest.fixture()
def app_env(prod_copy_rw, chroma_copy, tmp_path, monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    settings = build_settings({"APP_ENV": "test", "INSIGHT_DB_PATH": str(prod_copy_rw), "CHROMA_PATH": str(chroma_copy),
                               "INSIGHT_CONFIG_PATH": str(cfg), "LLM_MODE": "mock", "DEV_LOGIN": "1",
                               "PUBLIC_ORIGIN": ORIGIN})
    from backend.api.main import create_app

    app = create_app(settings)
    with TestClient(app) as client:
        llm_mock.reset_calls()
        yield SimpleNamespace(settings=settings, client=client, db=Path(prod_copy_rw))
    chroma.configure(build_settings({"APP_ENV": "test"}))


def _new_client(app_env) -> TestClient:
    return TestClient(app_env.client.app)


# ---------------------------------------------------------------- CSRF·Origin
@pytest.mark.slow
def test_csrf_and_origin_required_for_mutations(app_env):
    c = app_env.client
    c.get("/api/auth/me")
    token = c.cookies.get("csrf_token")
    assert token
    body = {"user_id": 1}
    assert c.post("/api/auth/dev-login", json=body).status_code == 403                                  # Origin 없음
    assert c.post("/api/auth/dev-login", json=body, headers={"Origin": ORIGIN}).status_code == 403      # 토큰 없음
    assert c.post("/api/auth/dev-login", json=body,
                  headers={"Origin": "https://evil.example", "X-CSRF-Token": token}).status_code == 403  # 타 출처
    assert c.post("/api/auth/dev-login", json=body,
                  headers={"Origin": ORIGIN, "X-CSRF-Token": token + "x"}).status_code == 403          # 불일치
    assert c.post("/api/auth/dev-login", json=body,
                  headers={"Referer": ORIGIN + "/feed", "X-CSRF-Token": token}).status_code == 200      # Referer 대체
    sid = c.cookies.get(auth.SESSION_COOKIE)
    assert sid
    # 로그인 후에도 토큰 없는 변경 요청은 거부 (세션 쿠키만으로는 불가)
    assert c.post("/api/insights/read-all", headers={"Origin": ORIGIN}).status_code == 403


@pytest.mark.slow
def test_session_cookie_flags(app_env):
    api = Api(app_env.client)
    r = api.post("/api/auth/dev-login", json={"user_id": 1})
    cookie = [v for k, v in r.headers.multi_items() if k == "set-cookie" and v.startswith(auth.SESSION_COOKIE)][0]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Max-Age=2592000" in cookie
    csrf = [v for k, v in app_env.client.get("/api/auth/me", cookies={}).headers.multi_items() if k == "set-cookie"]
    assert all("HttpOnly" not in v for v in csrf if v.startswith("csrf_token"))


# ---------------------------------------------------------------- 인증 필요
@pytest.mark.slow
def test_all_data_endpoints_require_login(app_env):
    c = _new_client(app_env)
    c.get("/api/auth/me")
    paths = json.loads(c.get("/api/openapi.json").text)["paths"]
    checked = 0
    for path, ops in paths.items():
        if path.startswith(("/api/auth/", "/api/health")):
            continue
        url = path.replace("{insight_id}", "1").replace("{job_id}", "1").replace("{session_id}", "1") \
            .replace("{entity_id}", "1").replace("{stock_id}", "1").replace("{group_id}", "1").replace("{video_id}", "x")
        for method in ops:
            h = {"Origin": ORIGIN, "X-CSRF-Token": c.cookies.get("csrf_token")}
            r = c.request(method.upper(), url, headers=h, json={})
            assert r.status_code == 401, (method, path, r.status_code)
            checked += 1
    assert checked >= 40


# ---------------------------------------------------------------- 사용자 권한
@pytest.mark.slow
def test_cross_user_access_returns_404(app_env):
    db = app_env.db
    conn = sqlite3.connect(db, isolation_level=None)
    iid = conn.execute("SELECT id FROM insights WHERE user_id = 1 LIMIT 1").fetchone()[0]
    rag_sid = conn.execute("SELECT id FROM rag_sessions WHERE user_id = 1 LIMIT 1").fetchone()
    stock = conn.execute("SELECT id FROM stocks WHERE user_id = 1 LIMIT 1").fetchone()
    group = conn.execute("SELECT id FROM stock_groups WHERE user_id = 1 LIMIT 1").fetchone()
    ent = conn.execute("SELECT id FROM wiki_entities WHERE user_id = 1 LIMIT 1").fetchone()
    ent2 = conn.execute("SELECT id FROM wiki_entities WHERE user_id = 1 LIMIT 1 OFFSET 1").fetchone()
    job_id, _ = jobq.enqueue(db, "noop", {}, user_id=1)

    other = Api(_new_client(app_env)).login(user_id=2)
    checks = [("get", f"/api/insights/{iid}"), ("delete", f"/api/insights/{iid}"), ("post", f"/api/insights/{iid}/read"),
              ("post", f"/api/insights/{iid}/reanalyze"), ("get", f"/api/jobs/{job_id}")]
    if rag_sid:
        checks += [("get", f"/api/rag/sessions/{rag_sid[0]}/messages"), ("delete", f"/api/rag/sessions/{rag_sid[0]}"),
                   ("delete", f"/api/rag/sessions/{rag_sid[0]}/messages")]
    if stock:
        checks += [("get", f"/api/stocks/{stock[0]}/prices"), ("get", f"/api/stocks/{stock[0]}/consensus"),
                   ("post", f"/api/stocks/{stock[0]}/fetch"), ("delete", f"/api/stocks/{stock[0]}")]
    if group:
        checks += [("delete", f"/api/stock-groups/{group[0]}")]
    if ent:
        checks += [("get", f"/api/wiki/entities/{ent[0]}")]
    for method, url in checks:
        r = getattr(other, method)(url) if method == "get" else getattr(other, method)(url, **({"json": {}} if method == "post" else {}))
        assert r.status_code == 404, (method, url, r.status_code, r.text)
    if ent and ent2:
        assert other.post("/api/wiki/merge", json={"keep_id": ent[0], "remove_id": ent2[0]}).status_code == 404
    if rag_sid:
        assert other.post("/api/rag/ask", json={"query": "q", "session_id": rag_sid[0]}).status_code == 404
    if group:
        assert other.post("/api/stocks", json={"symbol": "005930", "name": "삼성전자", "group_id": group[0]}).status_code == 404
    # 목록 엔드포인트는 남의 데이터를 포함하지 않음
    assert other.get("/api/insights").json()["items"] == []
    assert other.get("/api/rag/sessions").json()["items"] == []
    assert other.get("/api/stocks").json()["items"] == []
    assert other.get("/api/wiki/entities?period=all").json()["items"] == []
    assert other.get("/api/wiki/claim-channels").json()["items"] == []
    assert other.get("/api/wiki/channels").json()["items"] == []
    assert other.get("/api/jobs").json()["items"] == []
    # 원 소유자 데이터는 그대로
    assert conn.execute("SELECT COUNT(*) FROM insights WHERE id = ?", (iid,)).fetchone()[0] == 1
    owner = Api(_new_client(app_env)).login(user_id=1)
    assert owner.get(f"/api/insights/{iid}").status_code == 200


# ---------------------------------------------------------------- OAuth (Google 호출은 mock)
class FakeFlow:
    def __init__(self):
        self.code_verifier = "verifier-123"
        self.credentials = SimpleNamespace(to_json=lambda: json.dumps({"token": "t", "refresh_token": "r"}))

    def authorization_url(self, prompt=None):
        assert prompt == "consent"
        return "https://accounts.google.com/o/oauth2/auth?state=STATE123", "STATE123"

    def fetch_token(self, code, code_verifier):
        assert code == "CODE" and code_verifier == "verifier-123"


@pytest.mark.slow
def test_oauth_login_flow_with_state_binding(app_env, monkeypatch):
    from backend.services import youtube

    flows = []
    monkeypatch.setattr(auth, "_flow", lambda redirect_uri: flows.append(redirect_uri) or FakeFlow())
    monkeypatch.setattr(youtube, "build_youtube", lambda creds: (object(), None))
    monkeypatch.setattr(youtube, "fetch_channel_info", lambda yt: {"channel_id": "UC_new", "name": "새 사용자", "profile_image": ""})

    api = Api(_new_client(app_env))
    r = api.get("/api/auth/login")
    assert r.json()["url"].startswith("https://accounts.google.com/")
    assert flows == [ORIGIN]  # redirect_uri = 사이트 루트 (레거시 등록값과 동일 규칙)
    assert api.c.cookies.get(auth.OAUTH_STATE_COOKIE) == "STATE123"

    # 다른 브라우저(상태 쿠키 없음)에서 같은 state로 완료 시도 → 거부 (로그인 CSRF 방지)
    attacker = Api(_new_client(app_env))
    assert attacker.post("/api/auth/callback", json={"code": "CODE", "state": "STATE123"}).status_code == 400

    r = api.post("/api/auth/callback", json={"code": "CODE", "state": "STATE123"})
    assert r.status_code == 200, r.text
    me = api.get("/api/auth/me").json()
    assert me["authenticated"] and me["user"]["name"] == "새 사용자"
    # state 1회용
    api.c.cookies.set(auth.OAUTH_STATE_COOKIE, "STATE123")
    assert api.post("/api/auth/callback", json={"code": "CODE", "state": "STATE123"}).status_code == 400
    # 로그아웃 → 세션 삭제
    assert api.post("/api/auth/logout").status_code == 200
    assert api.get("/api/auth/me").json()["authenticated"] is False


@pytest.mark.slow
def test_legacy_session_cookie_still_works(app_env, monkeypatch):
    """레거시(Streamlit)에서 만든 sessions 행 + login_session_id 쿠키 → 새 API에서도 로그인 유지"""
    from backend.services import youtube

    calls = []
    monkeypatch.setattr(youtube, "build_youtube", lambda creds: (object(), None))
    monkeypatch.setattr(youtube, "fetch_channel_info",
                        lambda yt: calls.append(1) or {"channel_id": _channel_of_user1(app_env.db), "name": "u1", "profile_image": ""})
    conn = sqlite3.connect(app_env.db, isolation_level=None)
    conn.execute("INSERT INTO sessions (session_id, credentials_json) VALUES ('legacy-uuid', '{\"token\": \"x\"}')")
    c = _new_client(app_env)
    c.cookies.set(auth.LEGACY_SESSION_COOKIE, "legacy-uuid")
    assert c.get("/api/auth/me").json()["user"]["id"] == 1
    assert c.get("/api/insights?limit=1").status_code == 200
    assert len(calls) == 1  # 최초 1회만 YouTube 확인 후 매핑 저장
    assert conn.execute("SELECT user_id FROM sessions WHERE session_id='legacy-uuid'").fetchone()[0] == 1
    # 30일 지난 세션은 만료
    conn.execute("UPDATE sessions SET created_at = datetime('now','-31 days') WHERE session_id='legacy-uuid'")
    assert c.get("/api/insights?limit=1").status_code == 401


def _channel_of_user1(db) -> str:
    return sqlite3.connect(db).execute("SELECT channel_id FROM users WHERE id = 1").fetchone()[0]


# ---------------------------------------------------------------- 목록·상세
@pytest.mark.slow
def test_insight_buckets_paginate_like_legacy_sidebar(app_env):
    from backend.services import insights

    api = Api(app_env.client).login()
    counts = api.get("/api/insights/counts").json()
    total = []
    for bucket in ("today", "week", "past"):
        ids, cur = [], None
        while True:
            r = api.get("/api/insights", params={"bucket": bucket, "limit": 200, **({"cursor": cur} if cur else {})}).json()
            ids += [i["id"] for i in r["items"]]
            cur = r["next_cursor"]
            if not cur:
                break
        assert len(ids) == counts[bucket]
        total += ids
    assert total == [r["id"] for r in insights.list_insights(app_env.db, 1)]  # 레거시 정렬 순서 그대로
    read = insights.read_ids(app_env.db, 1)
    page = api.get("/api/insights", params={"limit": 50}).json()["items"]
    assert all(i["is_read"] == (i["id"] in read) for i in page)
    assert "analysis_result" not in page[0]  # 목록에는 본문 없음


@pytest.mark.slow
def test_etag_and_gzip(app_env):
    api = Api(app_env.client).login()
    r1 = api.get("/api/insights", params={"limit": 200}, headers={"Accept-Encoding": "gzip"})
    assert r1.headers.get("content-encoding") == "gzip" and r1.headers.get("etag")
    r2 = api.get("/api/insights", params={"limit": 200}, headers={"If-None-Match": r1.headers["etag"]})
    assert r2.status_code == 304 and r2.content == b""


# ---------------------------------------------------------------- 분석 (URL) → Worker
@pytest.mark.slow
def test_url_analysis_job_end_to_end(app_env, monkeypatch):
    from backend.services import pipeline

    monkeypatch.setattr(pipeline, "fetch_video_meta",
                        lambda db, uid, vid: {"channel_title": "메타채널", "published_at": "2026-12-01T00:00:00Z"})
    import random
    monkeypatch.setattr(random, "uniform", lambda a, b: 0.0)
    api = Api(app_env.client).login()
    url = "https://youtu.be/AbCdEfGhIjK"
    r = api.post("/api/analysis", json={"url": url, "model": "flash"})
    assert r.status_code == 200, r.text
    job_id = r.json()["job_id"]
    assert api.post("/api/analysis", json={"url": url, "model": "flash"}).json() == {"job_id": job_id, "created": False, "video_id": "AbCdEfGhIjK"}
    assert api.post("/api/analysis", json={"url": "https://example.com/x"}).status_code == 422
    assert api.post("/api/analysis", json={"url": url, "model": "qwen"}).status_code == 422  # Qwen 키 없음

    Worker(app_env.settings, 1).drain(timeout=60)
    job = api.get(f"/api/jobs/{job_id}").json()
    assert job["status"] == "done", job
    assert "steps" not in job or job["steps"] == {}  # 내부 체크포인트(자막·LLM 원문)는 API로 노출하지 않음
    d = api.get(f"/api/insights/{job['result']['insight_id']}").json()
    assert d["video_url"] == url and d["channel_title"] == "메타채널" and d["model_name"] == "gemini-3.8-flash"
    assert d["published_at"] == "2026-12-01T00:00:00Z"
    items = api.get("/api/insights", params={"limit": 1}).json()["items"]
    assert items[0]["id"] == d["id"] and items[0]["is_read"] is True  # 레거시: URL 분석 결과는 읽음 처리


# ---------------------------------------------------------------- 구독 피드
@pytest.mark.slow
def test_feed_cache_refresh_and_feed_analysis(app_env, monkeypatch):
    from datetime import datetime, timedelta

    from backend.services import youtube

    now = datetime.utcnow()
    vids = [{"video_id": f"feedvid{i:04d}", "title": f"영상{i}", "channel_title": f"채널{i % 2}",
             "thumbnail": "t.jpg", "published_at": (now - timedelta(days=i * 4)).strftime("%Y-%m-%dT%H:%M:%SZ")}
            for i in range(5)]
    monkeypatch.setattr(auth, "youtube_for_user", lambda db, uid: (lambda: object()))
    monkeypatch.setattr(youtube, "fetch_feed", lambda factory, days=30: vids)

    api = Api(app_env.client).login()
    r = api.get("/api/feed", params={"days": 7}).json()
    assert r["videos"] == [] and r["refresh_job_id"]
    assert api.get("/api/feed").json()["refresh_job_id"] == r["refresh_job_id"]  # 갱신 중복 등록 없음
    Worker(app_env.settings, 1).drain(timeout=30)
    r = api.get("/api/feed", params={"days": 7}).json()
    assert [v["video_id"] for v in r["videos"]] == ["feedvid0000", "feedvid0001"] and r["refresh_job_id"] is None
    assert len(api.get("/api/feed", params={"days": 30}).json()["videos"]) == 5

    api.post("/api/feed/hidden", json={"video_id": "feedvid0001"})
    assert [v["video_id"] for v in api.get("/api/feed", params={"days": 7}).json()["videos"]] == ["feedvid0000"]
    api.delete("/api/feed/hidden/feedvid0001")

    # 피드 분석: 채널·게시일은 서버 캐시 값 사용
    assert api.post("/api/analysis", json={"video_id": "notinfeed"}).status_code == 422
    job_id = api.post("/api/analysis", json={"video_id": "feedvid0000"}).json()["job_id"]
    assert api.get("/api/feed", params={"days": 7}).json()["videos"][0]["status"] == "queued"
    import random
    monkeypatch.setattr(random, "uniform", lambda a, b: 0.0)
    Worker(app_env.settings, 1).drain(timeout=60)
    assert api.get(f"/api/jobs/{job_id}").json()["status"] == "done"
    v0 = api.get("/api/feed", params={"days": 7}).json()["videos"][0]
    assert v0["status"] == "done"
    row = sqlite3.connect(app_env.db).execute(
        "SELECT id, channel_title, published_at, video_url, model_name FROM insights WHERE video_id='feedvid0000'").fetchone()
    assert v0["insight_id"] == row[0]
    assert row[1:] == ("채널0", vids[0]["published_at"], "https://www.youtube.com/watch?v=feedvid0000", "gemini-3.5-flash-lite")


# ---------------------------------------------------------------- RAG 스트리밍
def test_failed_feed_refresh_is_not_auto_requeued(app_env, monkeypatch):
    """갱신 실패(로그인 만료·할당량) 후 GET /api/feed 폴링이 작업을 무한 재등록하지 않음. 수동 새로고침은 허용"""
    def no_creds(db, uid):
        raise RuntimeError("로그인 세션이 없습니다. 다시 로그인해주세요.")

    monkeypatch.setattr(auth, "youtube_for_user", no_creds)
    api = Api(app_env.client).login()
    first = api.get("/api/feed").json()["refresh_job_id"]
    assert first
    Worker(app_env.settings, 1).drain(timeout=30)
    for _ in range(3):
        r = api.get("/api/feed").json()
        assert r["refresh_job_id"] is None and "로그인" in r["refresh_error"]
    n = sqlite3.connect(app_env.db).execute("SELECT COUNT(*) FROM jobs WHERE type='refresh_feed'").fetchone()[0]
    assert n == 1
    manual = api.post("/api/feed/refresh").json()
    assert manual["created"] and manual["job_id"] != first


def _sse(text: str) -> list[dict]:
    out = []
    for block in text.split("\n\n"):
        data = [ln[6:] for ln in block.splitlines() if ln.startswith("data: ")]
        if data:
            out.append(json.loads("".join(data)))
    return out


@pytest.mark.slow
def test_rag_stream_matches_original_agent(app_env):
    """스트리밍 답변 == 원본 RAGAgent.answer 결과 (같은 모델·프롬프트, mock 결정적 응답)"""
    from rag_agent import RAGAgent

    api = Api(app_env.client).login()
    q = "최근 반도체 전망을 정리해줘"
    r = api.post("/api/rag/ask", json={"query": q, "category": "경제"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = _sse(r.text)
    kinds = [e["type"] for e in events]
    assert kinds[0] == "stage" and events[0]["stage"] == "search" and kinds[-1] == "done"
    done = events[-1]
    if done["citations"]:  # 검색 결과가 있으면 답변이 스트리밍됨
        assert {"type": "stage", "stage": "answer"} in events
        assert "".join(e["text"] for e in events if e["type"] == "delta") == done["answer"]
    answer_calls = [c for c in llm_mock.CALLS if c["kind"] == "generativeai.generate_content" and c["model"] == "gemini-2.5-flash"]
    assert all(c["stream"] for c in answer_calls)
    streamed_prompt = answer_calls[-1]["prompt"] if answer_calls else None

    # 원본(스트림 수신자 없음) 실행과 비교
    llm_mock.reset_calls()
    orig = RAGAgent(db_path=str(app_env.db), chroma_path=str(app_env.settings.chroma_path), api_key="test-key", user_id=1) \
        .answer(q, filters={"category": "경제"}, chat_history=[])
    assert orig.answer == done["answer"]
    assert [c.source_id for c in orig.citations] == [c["source_id"] for c in done["citations"]]
    orig_calls = [c for c in llm_mock.CALLS if c["kind"] == "generativeai.generate_content" and c["model"] == "gemini-2.5-flash"]
    assert all(not c["stream"] for c in orig_calls)  # 수신자 없는 스레드에서는 원본과 동일(비스트리밍)
    if streamed_prompt:
        assert orig_calls[-1]["prompt"] == streamed_prompt  # 동일 프롬프트

    # 세션 생성·저장 (레거시와 동일: 제목 = 질문 30자)
    sid = done["session_id"]
    sessions = api.get("/api/rag/sessions").json()["items"]
    assert sessions[0]["id"] == sid and sessions[0]["title"] == q[:30]
    msgs = api.get(f"/api/rag/sessions/{sid}/messages").json()["items"]
    assert msgs[-1]["query"] == q and msgs[-1]["response"] == done["answer"]
    # 이어서 질문 → 같은 세션, 이전 대화가 프롬프트에 포함
    llm_mock.reset_calls()
    r2 = _sse(api.post("/api/rag/ask", json={"query": "그 중 메모리는?", "session_id": sid}).text)
    assert r2[-1]["session_id"] == sid
    if r2[-1]["citations"]:
        p = [c for c in llm_mock.CALLS if c["model"] == "gemini-2.5-flash"][-1]["prompt"]
        assert f"User: {q}" in p
    assert api.delete(f"/api/rag/sessions/{sid}/messages").status_code == 200
    assert api.get(f"/api/rag/sessions/{sid}/messages").json()["items"] == []


# ---------------------------------------------------------------- 위키
@pytest.mark.slow
def test_wiki_endpoints_match_legacy_queries(app_env):
    import wiki

    api = Api(app_env.client).login()
    db = str(app_env.db)
    ents = api.get("/api/wiki/entities", params={"period": "30d"}).json()["items"]
    assert ents == wiki.get_wiki_entities(db, 1, days=30, limit=100)
    if ents:
        d = api.get(f"/api/wiki/entities/{ents[0]['id']}").json()
        legacy = wiki.get_entity_detail(db, ents[0]["id"])
        assert {k: d[k] for k in legacy} == legacy
        assert d["claims"] == wiki.get_claims_for_entity(db, ents[0]["id"], limit=500)
    claims = api.get("/api/wiki/claims", params={"period": "90d", "sentiment": "BULLISH"}).json()["items"]
    assert claims == [c for c in wiki.get_all_claims(db, 1, days=90, limit=100) if c["sentiment"] == "BULLISH"]
    # 채널 요약: 채널·건수·주제는 레거시와 동일, 주장 통계는 사용자 범위(고아 주장 제외)
    new = api.get("/api/wiki/channels").json()["items"]
    old = wiki.get_channel_summary(db, 1)
    assert [(c["channel_title"], c["insight_count"], c["recent_topics"]) for c in new] == \
           [(c["channel_title"], c["insight_count"], c["recent_topics"]) for c in old]
    conn = sqlite3.connect(db)
    for c in new[:10]:
        expect = dict(conn.execute("""SELECT c.sentiment, COUNT(*) FROM wiki_claims c JOIN insights i ON i.id=c.insight_id
                                      WHERE i.user_id=1 AND c.channel_title=? GROUP BY c.sentiment""", (c["channel_title"],)).fetchall())
        assert c["sentiment_distribution"] == expect
    stats = api.get("/api/wiki/stats").json()
    assert stats == wiki.get_extraction_stats(db, 1)


# ---------------------------------------------------------------- 기타
@pytest.mark.slow
def test_factsheet_newspaper_summary(app_env, monkeypatch):
    api = Api(app_env.client).login()
    assert api.put("/api/settings/factsheet", json={"content": "테스트 팩트시트"}).status_code == 200
    assert json.loads(app_env.settings.config_path.read_text(encoding="utf-8"))["KEY_FIGURES_FACTSHEET"] == "테스트 팩트시트"
    assert api.get("/api/settings/factsheet").json()["content"] == "테스트 팩트시트"

    s = api.get("/api/summary", params={"days": 28, "source": "all"}).json()
    from backend.services import insights
    assert s == json.loads(json.dumps(insights.summary_data(app_env.db, 1, 28)))
    # 기본값은 youtube: ig: 항목 제외, instagram은 ig:만
    yt = api.get("/api/summary", params={"days": 28}).json()
    ig = api.get("/api/summary", params={"days": 28, "source": "instagram"}).json()
    assert len(yt["items"]) + len(ig["items"]) == len(s["items"])
    assert api.get("/api/summary", params={"days": 28, "source": "x"}).status_code == 422
    # 기간 직접 지정(start_date ~ end_date) 검증
    ranged = api.get("/api/summary", params={"start_date": "2026-07-01", "end_date": "2026-07-31", "source": "all"}).json()
    assert ranged == json.loads(json.dumps(insights.summary_data(app_env.db, 1, start_date="2026-07-01", end_date="2026-07-31", source="all")))
    assert api.get("/api/summary", params={"start_date": "2026-07-10", "end_date": "2026-07-01"}).status_code == 422
    assert api.get("/api/summary", params={"start_date": "2026-07-10"}).status_code == 422

    r = api.post("/api/newspapers", json={"start": "2026-11-01", "end": "2026-11-07"}).json()
    assert api.post("/api/newspapers", json={"start": "2026-11-01", "end": "2026-11-07"}).json()["job_id"] == r["job_id"]
    assert api.post("/api/newspapers", json={"start": "2026-11-08", "end": "2026-11-01"}).status_code == 422
    Worker(app_env.settings, 1).drain(timeout=60)
    job = api.get(f"/api/jobs/{r['job_id']}").json()
    assert job["status"] == "done", job
    papers = api.get("/api/newspapers").json()["items"]
    if not job["result"].get("empty"):
        assert papers[0]["target_period"] == "2026-11-01 ~ 2026-11-07"


@pytest.mark.slow
def test_dev_login_disabled_without_flag(prod_copy_rw, chroma_copy, tmp_path):
    from backend.api.main import create_app

    settings = build_settings({"APP_ENV": "test", "INSIGHT_DB_PATH": str(prod_copy_rw), "CHROMA_PATH": str(chroma_copy),
                               "INSIGHT_CONFIG_PATH": str(tmp_path / "c.json"), "PUBLIC_ORIGIN": ORIGIN})
    with TestClient(create_app(settings)) as c:
        api = Api(c)
        assert api.post("/api/auth/dev-login", json={"user_id": 1}).status_code == 404
        assert c.get("/api/auth/me").json()["dev_login"] is False
    assert build_settings({"APP_ENV": "production", "DEV_LOGIN": "1", "INSIGHT_DB_PATH": str(prod_copy_rw)}).dev_login is False
    chroma.configure(build_settings({"APP_ENV": "test"}))
