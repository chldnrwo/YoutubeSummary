"""인스타 릴스 분석: URL 정규화, 중복·길이·토큰 비용 가드, 정리(finally), 쿠키 오류, API 규칙 (모두 mock)"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

from backend.core import chroma, llm_mock
from backend.core.config import build_settings
from backend.services import instagram, pipeline
from backend.services import jobs as jobq
from backend.worker import Worker


@pytest.fixture()
def env(tmp_path, empty_db, monkeypatch):
    settings = build_settings({"APP_ENV": "test", "INSIGHT_DB_PATH": str(empty_db),
                               "CHROMA_PATH": str(tmp_path / "chroma"), "LLM_MODE": "mock",
                               "INSIGHT_CONFIG_PATH": str(tmp_path / "config.json"), "GOOGLE_API_KEY": "test-key"})
    monkeypatch.setenv("GOOGLE_API_KEY", "test-key")
    monkeypatch.setenv("INSTAGRAM_COOLDOWN_S", "0")
    for k in ("MOCK_REEL_TOKENS", "MOCK_REEL_DURATION"):
        monkeypatch.delenv(k, raising=False)
    llm_mock.install()
    llm_mock.reset_calls()
    chroma.configure(settings)
    conn = sqlite3.connect(empty_db)
    conn.execute("INSERT INTO users (id, channel_id, name) VALUES (1, 'UC1', 'u1')")
    conn.commit()
    yield settings
    chroma.configure(build_settings({"APP_ENV": "test"}))


def _submit(settings, code="ABCdef12345", **kw):
    payload = {"code": code, "video_id": f"ig:{code}", "model_option": "flash-lite", "high_res": False,
               "dry_run": False, **kw}
    jid, _ = jobq.enqueue(settings.db_path, "analyze_reel", payload, user_id=1, dedupe_key=f"t:{code}:{kw}", max_attempts=2)
    Worker(settings).drain(timeout=30)
    return jobq.get_job(settings.db_path, 1, jid)


def _no_remote_left():
    ups, dels = llm_mock.count("genai.files.upload"), llm_mock.count("genai.files.delete")
    assert ups == dels, f"업로드 {ups} / 삭제 {dels}"


# ---------------------------------------------------------------- URL 정규화
@pytest.mark.parametrize("url,code", [
    ("https://www.instagram.com/reel/ABCdef12345/?evlk=xyz&igsh=1", "ABCdef12345"),
    ("https://instagram.com/reels/ABCdef12345/", "ABCdef12345"),
    ("http://www.instagram.com/p/Cx_-1234567/#frag", "Cx_-1234567"),
    ("instagram.com/reel/ABCdef12345", "ABCdef12345"),
    ("https://www.instagram.com/someuser/reel/ABCdef12345/", "ABCdef12345"),
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", None),
    ("https://evil.com/instagram.com/reel/ABCdef12345", None),
    ("https://www.instagram.com/someuser/", None),
    ("", None),
])
def test_parse_instagram_url(url, code):
    assert instagram.parse_instagram_url(url) == code


def test_resolve_share_url_follows_redirect_only_on_instagram(monkeypatch):
    calls = []

    class R:
        def __init__(self, status, loc=None):
            self.status_code, self.headers = status, ({"Location": loc} if loc else {})

        def close(self):
            pass

    def fake_get(url, **kw):
        calls.append(url)
        return R(302, "https://www.instagram.com/reel/ABCdef12345/?igsh=1")

    import requests
    monkeypatch.setattr(requests, "get", fake_get)
    out = instagram.resolve_share_url("https://www.instagram.com/share/reel/BAbc123/")
    assert instagram.parse_instagram_url(out) == "ABCdef12345"
    assert instagram.resolve_share_url("https://evil.com/share/x") is None  # 인스타 호스트가 아니면 요청도 안 함
    assert len(calls) == 1


def test_cooldown_range_and_disable(monkeypatch):
    monkeypatch.setenv("INSTAGRAM_COOLDOWN_S", "5-10")
    assert instagram._cooldown_range() == (5.0, 10.0)
    monkeypatch.setenv("INSTAGRAM_COOLDOWN_S", "0")
    assert instagram._cooldown_range() == (0.0, 0.0)
    monkeypatch.setenv("INSTAGRAM_COOLDOWN_S", "garbage")
    assert instagram._cooldown_range() == (5.0, 10.0)


def test_format_selector_never_prefers_video_only(monkeypatch):
    monkeypatch.setattr(instagram.shutil, "which", lambda n: "/usr/bin/ffmpeg")
    assert instagram._format_selector().startswith("best[ext=mp4][acodec!=none]/bestvideo[ext=mp4]+bestaudio")
    monkeypatch.setattr(instagram.shutil, "which", lambda n: None)
    assert "bestvideo" not in instagram._format_selector()


# ---------------------------------------------------------------- 정상 경로
def test_happy_path_saves_once_with_meta_and_cleans_up(env):
    job = _submit(env)
    assert job["status"] == "done", job["error"]
    r = job["result"]
    assert r["insight_id"] and r["category"] == "AI 활용"
    assert llm_mock.count("genai.generate_content") == 1
    assert llm_mock.count("genai.count_tokens") == 1
    assert llm_mock.count("ig.probe") == 1 and llm_mock.count("ig.download") == 1
    _no_remote_left()
    db = sqlite3.connect(env.db_path)
    row = db.execute("SELECT video_id, video_url, channel_title, transcript, media_meta_json, wiki_extracted "
                     "FROM insights WHERE id = ?", (r["insight_id"],)).fetchone()
    assert row[0] == "ig:ABCdef12345" and row[1].endswith("/reel/ABCdef12345/")
    assert row[2] == "Instagram · @mock_creator" and "목업 캡션" in row[3] and row[5] == 1
    import json
    mm = json.loads(row[4])
    assert mm["source"] == "instagram" and mm["duration"] == 45 and mm["prompt_tokens"] == 9000 and mm["media_resolution"] == "medium"
    assert db.execute("SELECT COUNT(*) FROM insights_fts WHERE insights_fts MATCH '회의록'").fetchone()[0] == 1
    # RAG 색인: 출처 태그
    got = chroma.collection().get(ids=[chroma.doc_id(r["insight_id"], "ig:ABCdef12345")], include=["metadatas", "documents"])
    assert got["metadatas"][0]["source"] == "instagram" and got["documents"][0].startswith("Source: Instagram Reel")
    # 생성 설정: 시스템 프롬프트는 릴스 전용
    gen = [c for c in llm_mock.CALLS if c["kind"] == "genai.generate_content"][0]
    assert "AI 활용 팁" in gen["system_instruction"]


def test_duplicate_shortcode_skips_everything(env):
    assert _submit(env)["status"] == "done"
    llm_mock.reset_calls()
    job = _submit(env, dry_run=False, _again=1)
    assert job["result"]["duplicate"] is True
    assert sum(llm_mock.count(k) for k in ("ig.probe", "ig.download", "genai.generate_content", "genai.files.upload")) == 0


# ---------------------------------------------------------------- 비용 가드
def test_too_long_skips_before_download(env, monkeypatch):
    monkeypatch.setenv("MOCK_REEL_DURATION", "180")
    job = _submit(env)
    assert job["status"] == "done" and job["result"]["skipped"] == "too_long"
    assert "3분 이상 영상으로 자동 스킵됨" in job["result"]["message"]
    assert llm_mock.count("ig.probe") == 1
    assert sum(llm_mock.count(k) for k in ("ig.download", "genai.files.upload", "genai.count_tokens", "genai.generate_content")) == 0
    assert sqlite3.connect(env.db_path).execute("SELECT COUNT(*) FROM insights").fetchone()[0] == 0


def test_unknown_probe_duration_is_checked_after_download(env, monkeypatch):
    """인스타는 probe에 길이가 없을 수 있음 → 다운로드 결과 길이로 판정, 초과면 업로드·생성 전에 중단"""
    monkeypatch.setenv("MOCK_REEL_DURATION", "none")
    monkeypatch.setenv("MOCK_REEL_DOWNLOAD_DURATION", "200")
    job = _submit(env)
    assert job["result"]["skipped"] == "too_long" and "3분 이상" in job["result"]["message"]
    assert llm_mock.count("ig.download") == 1
    assert sum(llm_mock.count(k) for k in ("genai.files.upload", "genai.count_tokens", "genai.generate_content")) == 0
    llm_mock.reset_calls()
    monkeypatch.setenv("MOCK_REEL_DOWNLOAD_DURATION", "40")
    job = _submit(env, code="BBBBBBB0002")
    assert job["status"] == "done" and job["result"]["duration"] == 40


def test_token_limit_skips_generate_and_deletes_remote(env, monkeypatch):
    monkeypatch.setenv("MOCK_REEL_TOKENS", "30001")
    job = _submit(env)
    assert job["result"]["skipped"] == "token_limit" and "예상 토큰 초과로 스킵" in job["result"]["message"]
    assert llm_mock.count("genai.generate_content") == 0
    assert llm_mock.count("genai.files.delete") == 1
    assert sqlite3.connect(env.db_path).execute("SELECT COUNT(*) FROM insights").fetchone()[0] == 0


def test_high_res_uses_conservative_guard(env, monkeypatch):
    monkeypatch.setenv("MOCK_REEL_TOKENS", "15000")  # medium이면 통과, high 보정(×3=45000)이면 초과
    assert _submit(env, code="AAAAAAA0001")["status"] == "done"
    llm_mock.reset_calls()
    job = _submit(env, code="AAAAAAA0002", high_res=True)
    assert job["result"]["skipped"] == "token_limit" and job["result"]["guard_tokens"] >= 45000
    assert llm_mock.count("genai.generate_content") == 0


def test_dry_run_counts_only(env):
    job = _submit(env, dry_run=True)
    r = job["result"]
    assert r["dry_run"] is True and r["tokens"] == 9000 and r["duration"] == 45
    assert llm_mock.count("genai.generate_content") == 0 and llm_mock.count("genai.files.delete") == 1
    assert sqlite3.connect(env.db_path).execute("SELECT COUNT(*) FROM insights").fetchone()[0] == 0


def test_generate_error_still_cleans_up(env, monkeypatch):
    from backend.services import reel_analysis

    def boom(*a, **k):
        raise ValueError("generate failed")

    monkeypatch.setattr(reel_analysis, "generate", boom)
    job = _submit(env)
    assert job["status"] == "error"
    _no_remote_left()
    assert llm_mock.count("genai.files.delete") == 1


def test_temp_dir_removed(env, monkeypatch):
    import tempfile
    seen = []
    orig = llm_mock.fake_ig_download

    def spy(url, tmpdir):
        seen.append(tmpdir)
        return orig(url, tmpdir)

    monkeypatch.setattr(instagram, "download", spy)
    assert _submit(env)["status"] == "done"
    assert seen and not Path(seen[0]).exists()


def test_auth_error_is_permanent_and_clear(env, monkeypatch):
    def deny(url):
        raise instagram.InstagramAuthError(f"{instagram.AUTH_MESSAGE}: login required")

    monkeypatch.setattr(instagram, "probe", deny)
    job = _submit(env)
    assert job["status"] == "error" and job["attempts"] == 1  # 재시도 없음
    assert "인스타 쿠키 만료/로그인 필요" in job["error"]
    assert llm_mock.count("genai.generate_content") == 0


def test_map_error_detects_login_required():
    e = instagram._map_error(RuntimeError("ERROR: [Instagram] X: Requested content is not available, rate-limit reached or login required"))
    assert isinstance(e, instagram.InstagramAuthError) and "인스타 쿠키 만료/로그인 필요" in str(e)
    assert not isinstance(instagram._map_error(RuntimeError("disk full")), instagram.InstagramAuthError)


def test_thinking_config_by_model_family():
    from backend.services import reel_analysis as ra
    assert ra.thinking_config("gemini-2.5-flash-lite").thinking_budget == 0
    assert ra.thinking_config("gemini-2.5-pro").thinking_budget == 128
    assert ra.thinking_config("gemini-3.5-flash-lite").thinking_level.name == "MINIMAL"
    assert ra.thinking_config("gemini-3.8-flash", fallback=True).thinking_level.name == "LOW"
    assert ra.thinking_config("gemini-3.5-flash-lite").include_thoughts is False


# ---------------------------------------------------------------- API
@pytest.fixture()
def client(env, monkeypatch):
    from fastapi.testclient import TestClient
    from backend.api import deps
    from backend.api.main import create_app
    from backend.services.auth import SessionUser

    app = create_app(env)
    app.dependency_overrides[deps.current_user] = lambda: SessionUser("s1", 1, "u1", None, "UC1")
    app.dependency_overrides[deps.get_app_settings] = lambda: env
    tc = TestClient(app)
    tc.get("/api/auth/me")  # CSRF 쿠키 발급
    origin = env.public_origin

    class Api:
        def get(self, url):
            return tc.get(url)

        def post(self, url, json=None):
            return tc.post(url, json=json, headers={"Origin": origin, "X-CSRF-Token": tc.cookies.get("csrf_token", "")})

    return Api()


def test_api_reel_submit_normalizes_and_dedupes(client, env):
    r = client.post("/api/analysis", json={"url": "https://www.instagram.com/reel/ABCdef12345/?evlk=1&igsh=x", "dry_run": True})
    assert r.status_code == 200, r.text
    assert r.json()["video_id"] == "ig:ABCdef12345"
    job = jobq.get_job(env.db_path, 1, r.json()["job_id"])
    assert job["type"] == "analyze_reel" and job["payload"]["dry_run"] is True
    # 같은 shortcode 다른 쿼리 → 같은 대기 작업
    r2 = client.post("/api/analysis", json={"url": "https://instagram.com/reels/ABCdef12345/", "dry_run": True})
    assert r2.json()["job_id"] == r.json()["job_id"] and r2.json()["created"] is False


def test_api_reel_already_analyzed_409_without_job(client, env):
    assert _submit(env)["status"] == "done"
    before = sqlite3.connect(env.db_path).execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    r = client.post("/api/analysis", json={"url": "https://www.instagram.com/reel/ABCdef12345/?evlk=zzz"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "already_analyzed"
    assert sqlite3.connect(env.db_path).execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == before


def test_api_rules_qwen_bad_url_reanalyze_detail(client, env):
    assert client.post("/api/analysis", json={"url": "https://www.instagram.com/reel/ABCdef12345/", "model": "qwen"}).status_code == 422
    assert client.post("/api/analysis", json={"url": "https://www.instagram.com/someuser/"}).status_code == 422
    assert client.post("/api/analysis", json={"url": "https://example.com/x"}).status_code == 422
    job = _submit(env)
    iid = job["result"]["insight_id"]
    assert client.post(f"/api/insights/{iid}/reanalyze", json={"model": "flash-lite"}).status_code == 409
    d = client.get(f"/api/insights/{iid}").json()
    assert d["source"] == "instagram" and d["thumbnail_url"] is None and d["media_meta"]["duration"] == 45
    assert "media_meta_json" not in d


def test_reel_excluded_from_newspaper_and_wiki(env):
    from backend.services import insights
    job = _submit(env)
    assert job["status"] == "done"
    assert insights.insights_for_newspaper(env.db_path, 1, "2000-01-01", "2100-01-01") == []
    jid, _ = jobq.enqueue(env.db_path, "extract_wiki", {"insight_id": job["result"]["insight_id"]}, user_id=1)
    Worker(env).drain(timeout=10)
    assert jobq.get_job(env.db_path, 1, jid)["result"]["wiki"] == "skip"


def test_proxy_and_anonymous_mode(monkeypatch, tmp_path):
    from backend.services import transcript_core
    cfg = tmp_path / "config.json"
    cfg.write_text('{"WEBSHARE_PROXY": {"enabled": true, "username": "u", "password": "p"}}', encoding="utf-8")
    monkeypatch.setattr(transcript_core, "CONFIG_PATH", cfg)
    for k in ("INSTAGRAM_COOKIES_PATH", "INSTAGRAM_COOKIES_BROWSER", "INSTAGRAM_PROXY_URL"):
        monkeypatch.delenv(k, raising=False)
    # 쿠키 없음: 오류 없이 비로그인 + Webshare fallback
    o = instagram.ydl_base_opts()
    assert "cookiefile" not in o and o["proxy"] == "http://u:p@p.webshare.io:80"
    # 명시 프록시가 우선
    monkeypatch.setenv("INSTAGRAM_PROXY_URL", "http://x:y@1.2.3.4:8080")
    assert instagram.ydl_base_opts()["proxy"] == "http://x:y@1.2.3.4:8080"
    # 쿠키 사용 시 회전 프록시 fallback 금지(명시 프록시가 없으면 프록시 없음)
    monkeypatch.delenv("INSTAGRAM_PROXY_URL")
    ck = tmp_path / "c.txt"
    ck.write_text("# Netscape", encoding="utf-8")
    monkeypatch.setenv("INSTAGRAM_COOKIES_PATH", str(ck))
    o = instagram.ydl_base_opts()
    assert o["cookiefile"] == str(ck) and "proxy" not in o
