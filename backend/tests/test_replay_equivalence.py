"""M6: 같은 LLM 응답을 재생해 파싱·저장·후처리가 레거시 원본과 같은지 확인 (live Gemini 호출 없음)

LLM이 응답을 만든 이후의 모든 경로(Frozen 파싱 → 신규 저장/FTS → Chroma 문서·메타데이터)를 고정 응답으로 검증한다.
이 테스트가 통과해도 **분석 품질(통계적 동등성)이 입증되는 것은 아니다** — id861 GT 커버리지 6/7/6 → 5/4/5는
표본 3회로는 판단할 수 없어 '미확정'으로 기록한다 (BENCHMARK.md 6.4).
"""
from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import chroma, llm_mock
from backend.core.config import build_settings
from backend.services import jobs as jobq
from backend.tools.legacy_loader import ANALYSIS_NAMES, load_legacy
from backend.worker import Worker

REPO = Path(__file__).resolve().parents[2]
RECORDED = sorted((REPO / "data" / "baseline" / "before").glob("analysis_*.md"))  # 실제 live 응답 기록(gitignore)

SYNTHETIC = {
    "markdown_semis": "# [HBM 공급 부족과 메모리 슈퍼사이클]\n\n## Part 1. 핵심 요약\n- HBM과 DRAM 가격 상승\n\n## Part 2. 상세\n본문",
    "markdown_rates": "# 금리 인하 시점 논쟁\n\n## Part 1\n연준과 국채 금리, 환율 이야기",
    "markdown_part_first": "# Part 1. 시작\n내용만 있고 제목은 없음",
    "json_fenced": '```json\n{"title": "JSON 제목", "category": "부동산", "analysis": "줄1\\n줄2 아파트"}\n```',
    "json_bare": '{"title": "맨 JSON", "analysis": "본문 {중괄호} 포함"}',
    "plain_text": "제목 없는 평문 응답입니다. 아무 키워드도 없음.",
}


def _cases():
    for k, v in SYNTHETIC.items():
        yield pytest.param(v, id=k)
    for p in RECORDED:
        yield pytest.param(p.read_text(encoding="utf-8"), id=p.stem)


@pytest.fixture()
def replay_env(tmp_path, synth_db, monkeypatch):
    settings = build_settings({"APP_ENV": "test", "INSIGHT_DB_PATH": str(synth_db), "CHROMA_PATH": str(tmp_path / "chroma"),
                               "LLM_MODE": "mock", "INSIGHT_CONFIG_PATH": str(tmp_path / "config.json"),
                               "GOOGLE_API_KEY": "k"})
    monkeypatch.setenv("GOOGLE_API_KEY", "k")
    llm_mock.install()
    from backend.services import transcript_core
    monkeypatch.setattr(transcript_core, "DB_PATH", settings.db_path)
    monkeypatch.setattr(transcript_core, "_last_transcript_request_time", 0)
    import random
    monkeypatch.setattr(random, "uniform", lambda a, b: 0.0)
    chroma.configure(settings)
    yield settings
    chroma.configure(build_settings({"APP_ENV": "test"}))


def _replay(monkeypatch, text: str):
    def gen(self, model, contents, config=None):
        llm_mock._record("genai.generate_content", model=model, contents=contents,
                         system_instruction=getattr(config, "system_instruction", None))
        return SimpleNamespace(text=text, usage_metadata=SimpleNamespace(
            prompt_token_count=1, candidates_token_count=1, thoughts_token_count=0, total_token_count=2),
            candidates=[SimpleNamespace(finish_reason="STOP")])

    monkeypatch.setattr(llm_mock._FakeModels, "generate_content", gen)


@pytest.mark.parametrize("raw", list(_cases()))
def test_replayed_response_parses_saves_and_indexes_like_legacy(raw, replay_env, monkeypatch):
    from backend.services import analysis, pipeline

    _replay(monkeypatch, raw)
    transcript = "재생 테스트 자막 " * 20

    # 1) 파싱: 신규 서비스 == 레거시 원본 (같은 응답 → 같은 title/category/analysis/model)
    legacy = load_legacy(ANALYSIS_NAMES, db_path=replay_env.db_path)
    old = legacy.analyze_with_gemini(transcript, "k", force_model="gemini-3.5-flash-lite", qwen_api_key="")
    new = analysis.run_analysis(transcript, "k", "flash-lite")
    assert new == old
    title, category, analysis_text, model_name = old

    # 2) 저장·후처리: Worker가 만든 행과 Chroma 문서가 레거시 save_insight와 같은 값
    upserts = []
    monkeypatch.setattr(chroma, "upsert_insight_doc", lambda iid, vid, emb, doc, meta: upserts.append((iid, vid, doc, meta)))
    monkeypatch.setattr(pipeline, "_wiki_step", lambda *a, **k: "skip")
    from backend.services import transcript_core
    monkeypatch.setattr(transcript_core, "get_transcript", lambda vid: transcript)
    jid = jobq.enqueue(replay_env.db_path, "analyze_video",
                       {"video_id": "vidreplay01", "model_option": "flash-lite", "channel_title": "채널",
                        "published_at": "2026-12-14T00:00:00Z"}, user_id=1, dedupe_key="analyze:1:vidreplay01")[0]
    Worker(replay_env, 1).drain(timeout=30)
    assert jobq.get_job(replay_env.db_path, 1, jid)["status"] == "done"

    conn = sqlite3.connect(replay_env.db_path)
    row = conn.execute("SELECT id, title, analysis_result, category, model_name, transcript, user_id FROM insights "
                       "WHERE video_id='vidreplay01'").fetchone()
    assert row[1:6] == (title, analysis_text, category, model_name, transcript) and row[6] == 1
    assert conn.execute("SELECT COUNT(*) FROM insights WHERE video_id='vidreplay01'").fetchone()[0] == 1
    assert conn.execute("SELECT 1 FROM insights_fts WHERE rowid=?", (row[0],)).fetchone()  # 검색 색인 존재

    # 레거시 save_insight(app.py 549~572행)와 같은 문서 텍스트·메타데이터
    iid, vid, doc, meta = upserts[0]
    assert (iid, vid) == (row[0], "vidreplay01")
    assert doc == f"Title: {title}\n\nAnalysis:\n{analysis_text}"
    assert meta == {"video_id": "vidreplay01", "title": title if title else "제목 없음",
                    "video_url": "https://www.youtube.com/watch?v=vidreplay01", "created_at": "2026-12-14T00:00:00Z",
                    "user_id": 1, "category": category if category else "그 외"}
