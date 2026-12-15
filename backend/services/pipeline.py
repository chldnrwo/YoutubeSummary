"""
작업 핸들러 (Worker에서 실행)

analyze_video 단계와 멱등성 (ADR-012):
  1. transcript  — get_transcript(원본). 결과를 체크포인트에 저장 → 재시도 시 자막 재요청 없음
  2. llm         — run_analysis(원본 analyze_with_gemini). 결과 체크포인트 → 재시도 시 Gemini 재호출 없음
  3. saved       — insights INSERT + insights_fts INSERT + 체크포인트를 **한 트랜잭션**으로 → 정확히 1회 저장
  4. chroma      — 임베딩 + upsert(결정적 id) → 재실행해도 중복 없음
  5. wiki        — wiki_extracted=1이면 건너뜀. extract_wiki_data(원본)는 자체 트랜잭션·멱등
레거시 save_insight와 같은 값(컬럼, 임베딩 텍스트, 메타데이터, 모델)을 사용합니다.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import date
from pathlib import Path
from typing import Callable

from backend.core import chroma
from backend.core.config import Settings
from backend.core.db import transaction
from backend.services import jobs as jobq

EMBED_MODEL = "models/gemini-embedding-2"

# 일시적 오류 판별 (재시도 대상)
_TRANSIENT = re.compile(
    r"429|500|502|503|504|resource.?exhausted|unavailable|deadline|timed? ?out|timeout|"
    r"connection|temporar|too many|rate.?limit|overloaded|blocked|ban|database is locked|busy", re.I)


def is_transient(exc: BaseException) -> bool:
    if isinstance(exc, (ValueError, KeyError, TypeError, PermissionError)):
        return False
    return bool(_TRANSIENT.search(f"{type(exc).__name__} {exc}"))


class JobContext:
    """핸들러에 주입되는 실행 컨텍스트 (펜싱된 체크포인트·진행률)"""

    def __init__(self, settings: Settings, job: dict, worker_id: str):
        self.settings = settings
        self.db = settings.db_path
        self.job = job
        self.worker_id = worker_id
        self.steps: dict = dict(job.get("steps") or {})

    def save(self, patch: dict, progress: str | None = None) -> None:
        jobq.checkpoint(self.db, self.job["id"], self.worker_id, patch, progress)
        self.steps.update(patch)

    def progress(self, text: str) -> None:
        jobq.set_progress(self.db, self.job["id"], self.worker_id, text)


# ---------------------------------------------------------------- 공통 단계
def _embed_and_upsert(insight_id: int, video_id: str, title: str, analysis_result: str, video_url: str,
                      published_at: str | None, user_id: int | None, category: str | None) -> None:
    """레거시 save_insight의 Chroma 블록과 같은 텍스트·메타데이터 (add → upsert)"""
    import google.generativeai as genai

    text_to_embed = f"Title: {title}\n\nAnalysis:\n{analysis_result}"
    embedding = genai.embed_content(model=EMBED_MODEL, content=text_to_embed,
                                    task_type="retrieval_document")['embedding']
    chroma.upsert_insight_doc(insight_id, video_id, embedding, text_to_embed, {
        "video_id": video_id,
        "title": title if title else "제목 없음",
        "video_url": video_url,
        "created_at": published_at if published_at else "",
        "user_id": user_id if user_id else -1,
        "category": category if category else "그 외",
    })


def _wiki_step(ctx: JobContext, insight_id: int, user_id: int | None) -> str:
    import wiki

    row = ctx_conn(ctx).execute("SELECT wiki_extracted FROM insights WHERE id = ?", (insight_id,)).fetchone()
    if row and row[0] == 1:
        return "skip"
    api_key = ctx.settings.google_api_key  # 레거시와 동일하게 config.json 키 사용
    if not (api_key and user_id):
        return "no-key"
    wiki.extract_wiki_data(str(ctx.db), insight_id, api_key, user_id)
    return "done"


def ctx_conn(ctx: JobContext):
    from backend.core.db import get_conn
    return get_conn(ctx.db)


# ---------------------------------------------------------------- 영상 메타데이터 (URL 분석)
def fetch_video_meta(db: Path, user_id: int, video_id: str) -> dict:
    """레거시 URL 분석과 동일: YouTube Data API(사용자 자격증명) → 실패 시 oEmbed로 채널명만. 오류는 무시."""
    meta: dict = {"channel_title": None, "published_at": None}
    try:
        from backend.services import auth

        yt = auth.youtube_for_user(db, user_id)()
        resp = yt.videos().list(part="snippet", id=video_id).execute()
        if resp.get("items"):
            snippet = resp["items"][0]["snippet"]
            meta = {"channel_title": snippet.get("channelTitle"), "published_at": snippet.get("publishedAt")}
    except Exception as e:
        print(f"[URL_ANALYSIS] YouTube API fetch failed: {e}")
    if not meta["channel_title"]:
        try:
            import requests

            r = requests.get(f"https://www.youtube.com/oembed?url=https://www.youtube.com/watch?v={video_id}&format=json",
                             timeout=5)
            if r.status_code == 200:
                meta["channel_title"] = r.json().get('author_name')
        except Exception:
            pass
    return meta


# ---------------------------------------------------------------- analyze_video
def handle_analyze_video(ctx: JobContext) -> dict:
    from backend.services import analysis
    from backend.services.transcript_core import get_transcript

    p = ctx.job["payload"]
    video_id, user_id = p["video_id"], ctx.job["user_id"]
    # URL 분석은 레거시와 같이 사용자가 입력한 URL을 저장, 구독 피드는 표준 URL
    video_url = p.get("video_url") or f"https://www.youtube.com/watch?v={video_id}"

    if "transcript" not in ctx.steps:
        ctx.progress("자막 추출 중")
        ctx.save({"transcript": get_transcript(video_id)}, "자막 추출 완료")
    transcript = ctx.steps["transcript"]

    if "llm" not in ctx.steps:
        ctx.progress("AI 분석 중")
        title, category, analysis_text, model_name = analysis.run_analysis(
            transcript, ctx.settings.google_api_key, p.get("model_option"), ctx.settings.qwen_api_key)
        ctx.save({"llm": {"title": title, "category": category, "analysis": analysis_text, "model": model_name}},
                 "AI 분석 완료")
    llm = ctx.steps["llm"]

    if p.get("fetch_meta") and "meta" not in ctx.steps:
        ctx.save({"meta": fetch_video_meta(ctx.db, user_id, video_id)})
    meta = ctx.steps.get("meta") or {}
    published_at = meta.get("published_at") if p.get("fetch_meta") else p.get("published_at")
    channel_title = meta.get("channel_title") if p.get("fetch_meta") else p.get("channel_title")

    if "saved" not in ctx.steps:
        with transaction(ctx.db) as conn:
            cur = conn.execute("""
                INSERT INTO insights (video_id, video_url, title, transcript, analysis_result, user_id, published_at, category, channel_title, model_name)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (video_id, video_url, llm["title"], transcript, llm["analysis"], user_id, published_at,
                  llm["category"], channel_title, llm["model"]))
            insight_id = cur.lastrowid
            conn.execute("INSERT INTO insights_fts(rowid, title, analysis_result, transcript) VALUES (?, ?, ?, ?)",
                         (insight_id, llm["title"], llm["analysis"], transcript))
            if p.get("mark_read"):  # 레거시 URL 분석: 저장 직후 읽음 처리
                conn.execute("INSERT OR IGNORE INTO read_insights (user_id, insight_id) VALUES (?, ?)", (user_id, insight_id))
            jobq.checkpoint_in(conn, ctx.job["id"], ctx.worker_id, {"saved": insight_id}, "저장 완료")
        ctx.steps["saved"] = insight_id
    insight_id = ctx.steps["saved"]

    warnings = []
    if "chroma" not in ctx.steps:
        try:
            _embed_and_upsert(insight_id, video_id, llm["title"], llm["analysis"], video_url,
                              published_at, user_id, llm["category"])
            ctx.save({"chroma": True}, "검색 색인 완료")
        except Exception as e:  # 레거시와 동일하게 분석 자체는 성공 처리, 색인은 별도 재시도 작업
            warnings.append(f"chroma: {e}")
            jobq.enqueue(ctx.db, "index_insight", {"insight_id": insight_id}, user_id=user_id,
                         dedupe_key=f"index:{insight_id}", max_attempts=5)

    if "wiki" not in ctx.steps:
        try:
            ctx.save({"wiki": _wiki_step(ctx, insight_id, user_id)}, "위키 추출 완료")
        except Exception as e:  # extract_wiki_data가 wiki_extracted=-1 기록 (관리 탭에서 재추출)
            warnings.append(f"wiki: {e}")
            ctx.save({"wiki": "error"})

    return {"insight_id": insight_id, "title": llm["title"], "category": llm["category"],
            "model": llm["model"], "warnings": warnings}


# ---------------------------------------------------------------- reanalyze
def handle_reanalyze(ctx: JobContext) -> dict:
    """레거시 재분석과 동일하게 행을 덮어쓰고, 추가로 FTS·Chroma 색인을 갱신 (ADR-009)"""
    from backend.services import analysis
    from backend.services.transcript_core import get_transcript

    p = ctx.job["payload"]
    insight_id, user_id = p["insight_id"], ctx.job["user_id"]
    row = ctx_conn(ctx).execute("SELECT video_id, video_url, published_at, title, analysis_result, transcript "
                                "FROM insights WHERE id = ? AND user_id = ?", (insight_id, user_id)).fetchone()
    if not row:
        raise PermissionError(f"insight {insight_id} 없음 또는 권한 없음")

    if "llm" not in ctx.steps:
        ctx.progress("자막 확인 중")
        transcript = get_transcript(row["video_id"])  # DB 캐시 적중
        ctx.progress("AI 재분석 중")
        title, category, analysis_text, model_name = analysis.run_analysis(
            transcript, ctx.settings.google_api_key, p.get("model_option"), ctx.settings.qwen_api_key)
        ctx.save({"llm": {"title": title, "category": category, "analysis": analysis_text, "model": model_name}},
                 "AI 재분석 완료")
    llm = ctx.steps["llm"]

    if "saved" not in ctx.steps:
        with transaction(ctx.db) as conn:
            conn.execute("INSERT INTO insights_fts(insights_fts, rowid, title, analysis_result, transcript) VALUES('delete', ?, ?, ?, ?)",
                         (insight_id, row["title"], row["analysis_result"], row["transcript"]))
            conn.execute("UPDATE insights SET title = ?, category = ?, analysis_result = ?, model_name = ? WHERE id = ?",
                         (llm["title"], llm["category"], llm["analysis"], llm["model"], insight_id))
            conn.execute("INSERT INTO insights_fts(rowid, title, analysis_result, transcript) VALUES (?, ?, ?, ?)",
                         (insight_id, llm["title"], llm["analysis"], row["transcript"]))
            jobq.checkpoint_in(conn, ctx.job["id"], ctx.worker_id, {"saved": True}, "저장 완료")
        ctx.steps["saved"] = True

    if "chroma" not in ctx.steps:
        _embed_and_upsert(insight_id, row["video_id"], llm["title"], llm["analysis"], row["video_url"],
                          row["published_at"], user_id, llm["category"])
        ctx.save({"chroma": True}, "검색 색인 완료")
    return {"insight_id": insight_id, "title": llm["title"], "model": llm["model"]}


# ---------------------------------------------------------------- 색인 보조 작업
def handle_index_insight(ctx: JobContext) -> dict:
    iid = ctx.job["payload"]["insight_id"]
    row = ctx_conn(ctx).execute("SELECT id, video_id, video_url, title, analysis_result, published_at, user_id, category "
                                "FROM insights WHERE id = ?", (iid,)).fetchone()
    if not row:
        return {"skipped": "deleted"}
    _embed_and_upsert(row["id"], row["video_id"], row["title"], row["analysis_result"], row["video_url"],
                      row["published_at"], row["user_id"], row["category"])
    return {"insight_id": iid}


def handle_delete_index(ctx: JobContext) -> dict:
    p = ctx.job["payload"]
    chroma.delete_insight_doc(p["insight_id"], p["video_id"])
    return {"deleted": p["insight_id"]}


def handle_extract_wiki(ctx: JobContext) -> dict:
    iid = ctx.job["payload"]["insight_id"]
    return {"insight_id": iid, "wiki": _wiki_step(ctx, iid, ctx.job["user_id"])}


# ---------------------------------------------------------------- 신문
def handle_generate_newspaper(ctx: JobContext) -> dict:
    from backend.services import newspapers
    from backend.services.analysis_core import generate_newspaper_section

    p = ctx.job["payload"]
    if "result" in ctx.steps:
        return ctx.steps["result"]

    def cached_section(cat: str, text: str, key: str) -> str:
        sections = ctx.steps.get("sections", {})
        if cat not in sections:  # 재시도 시 완료된 섹션은 재생성하지 않음
            ctx.progress(f"'{cat}' 섹션 작성 중")
            sections = {**sections, cat: generate_newspaper_section(cat, text, key)}
            ctx.save({"sections": sections})
        return sections[cat]

    res = newspapers.build_newspaper(ctx.db, ctx.job["user_id"], date.fromisoformat(p["start"]),
                                     date.fromisoformat(p["end"]), ctx.settings.google_api_key,
                                     generate_section=cached_section)
    out = res or {"empty": True}
    ctx.save({"result": out})
    return out


# ---------------------------------------------------------------- 주식
_naver_lock = threading.Lock()


def handle_fetch_stock(ctx: JobContext) -> dict:
    """네이버 요청은 Worker 프로세스 안에서 직렬화하고 1초 간격 유지 (레거시 전체 수집과 같은 속도)"""
    from backend.services import stocks

    p = ctx.job["payload"]
    with _naver_lock:
        try:
            if p.get("kind") == "consensus":
                return stocks.fetch_and_store_consensus(ctx.db, p["stock_id"], p["symbol"])
            return stocks.fetch_and_store_daily(ctx.db, p["stock_id"], p["symbol"], pages=p.get("pages", 25))
        finally:
            time.sleep(1)


def handle_scheduled_stock_fetch(ctx: JobContext) -> dict:
    """평일 18:00: 등록 종목 최근 1페이지 수집 (레거시와 동일 간격 1초, 각 종목 id에 저장 — ADR-009)"""
    from backend.services import stocks

    done = dict(ctx.steps.get("done", {}))
    for s in stocks.scheduled_targets(ctx.db):
        key = str(s["id"])
        if key in done:
            continue
        try:
            done[key] = stocks.fetch_and_store_daily(ctx.db, s["id"], s["symbol"], pages=1)["inserted"]
        except Exception as e:
            done[key] = f"error: {e}"
        ctx.save({"done": done}, f"{len(done)}개 종목 처리")
        time.sleep(1)
    return {"stocks": len(done)}


# ---------------------------------------------------------------- 구독 피드
def handle_refresh_feed(ctx: JobContext) -> dict:
    from backend.services import auth, feed, youtube

    user_id = ctx.job["user_id"]
    ctx.progress("구독 채널 조회 중")
    videos = youtube.fetch_feed(auth.youtube_for_user(ctx.db, user_id), days=feed.MAX_FETCH_DAYS)
    feed.store(ctx.db, user_id, videos)
    return {"videos": len(videos)}


HANDLERS: dict[str, Callable[[JobContext], dict]] = {
    "refresh_feed": handle_refresh_feed,
    "analyze_video": handle_analyze_video,
    "reanalyze": handle_reanalyze,
    "index_insight": handle_index_insight,
    "delete_index": handle_delete_index,
    "extract_wiki": handle_extract_wiki,
    "generate_newspaper": handle_generate_newspaper,
    "fetch_stock": handle_fetch_stock,
    "scheduled_stock_fetch": handle_scheduled_stock_fetch,
}
