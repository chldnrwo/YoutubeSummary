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

import json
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

# 일시적 오류 판별 (재시도 대상). 재시도는 LLM 재호출 비용으로 이어지므로 보수적으로 분류합니다 (ADR-019).
#  1) 영구 오류(잘못된 요청·권한·안전 차단·일일 할당량 소진)는 절대 재시도하지 않음
#  2) HTTP 상태 코드는 예외 속성(code/status_code/status)으로 판단 — 메시지 속 임의의 숫자("500자")에 반응하지 않음
#  3) 속성이 없을 때만 좁은 문구(타임아웃·연결 끊김·과부하·DB 잠금)로 판단
_PERMANENT_TEXT = re.compile(
    r"per.?day|daily (quota|limit)|quota.{0,40}(exceeded|exhausted).{0,40}(day|billing)|billing|"
    r"api.?key.{0,20}(invalid|not valid|expired)|invalid.{0,10}api.?key|permission.?denied|"
    r"safety|prohibited|blocked (due|by|because)|prompt.{0,20}blocked|block_reason|recitation|"
    r"invalid.?argument|failed.?precondition|not.?found|unauthenticated|"
    r"자막.{0,10}(없|비활성)|transcripts? (are|is) disabled|no transcript", re.I)
_TRANSIENT_TEXT = re.compile(
    r"resource.?exhausted|service unavailable|unavailable|deadline exceeded|timed? ?out|"
    r"connection (reset|aborted|refused|error|closed)|remote(ly)? (end )?closed|temporarily|"
    r"rate.?limit|too many requests|overloaded|server error|"
    r"database (table )?is (locked|busy)", re.I)
_RETRY_STATUS = {408, 425, 429, 500, 502, 503, 504}
_PERMANENT_STATUS = {400, 401, 403, 404, 409, 410, 413, 422}


def _status_of(exc: BaseException) -> int | None:
    for attr in ("status_code", "code", "status"):
        v = getattr(exc, attr, None)
        if isinstance(v, int) and 100 <= int(v) <= 599:
            return int(v)
    resp = getattr(exc, "response", None)
    v = getattr(resp, "status_code", None)
    return int(v) if isinstance(v, int) else None


def is_transient(exc: BaseException) -> bool:
    import sqlite3

    if isinstance(exc, (ValueError, KeyError, TypeError, PermissionError, AttributeError, LookupError)):
        return False
    text = f"{type(exc).__name__} {exc}"
    if _PERMANENT_TEXT.search(text):
        return False
    status = _status_of(exc)
    if status is not None:
        return status in _RETRY_STATUS and status not in _PERMANENT_STATUS
    if isinstance(exc, sqlite3.OperationalError):
        return bool(re.search(r"locked|busy", str(exc), re.I))
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    return bool(_TRANSIENT_TEXT.search(text))


class JobContext:
    """핸들러에 주입되는 실행 컨텍스트 (펜싱된 체크포인트·진행률)"""

    def __init__(self, settings: Settings, job: dict, worker_id: str, lost: "threading.Event | None" = None):
        self.lost = lost or threading.Event()   # 하트비트가 리스 상실을 감지하면 set
        self.settings = settings
        self.db = settings.db_path
        self.job = job
        self.worker_id = worker_id
        self.steps: dict = dict(job.get("steps") or {})

    def check_lease(self) -> None:
        """리스를 잃었으면 즉시 중단 (이미 시작한 외부 호출은 못 막지만, 다음 비싼 단계는 시작하지 않음)"""
        if self.lost.is_set():
            raise jobq.LeaseLost(self.job["id"])

    def save(self, patch: dict, progress: str | None = None, drop: tuple[str, ...] = ()) -> None:
        self.check_lease()
        jobq.checkpoint(self.db, self.job["id"], self.worker_id, patch, progress, drop=drop)
        self.steps.update(patch)
        for k in drop:
            self.steps.pop(k, None)

    def progress(self, text: str) -> None:
        self.check_lease()
        jobq.set_progress(self.db, self.job["id"], self.worker_id, text)


# ---------------------------------------------------------------- 공통 단계
def _embed_and_upsert(insight_id: int, video_id: str, title: str, analysis_result: str, video_url: str,
                      published_at: str | None, user_id: int | None, category: str | None) -> None:
    """레거시 save_insight의 Chroma 블록과 같은 텍스트·메타데이터 (add → upsert)"""
    import google.generativeai as genai

    is_reel = video_id.startswith("ig:")  # 인스타 릴스: 출처 태그를 임베딩 텍스트·메타데이터에 추가
    text_to_embed = f"Title: {title}\n\nAnalysis:\n{analysis_result}"
    if is_reel:
        text_to_embed = f"Source: Instagram Reel\n{text_to_embed}"
    embedding = genai.embed_content(model=EMBED_MODEL, content=text_to_embed,
                                    task_type="retrieval_document")['embedding']
    chroma.upsert_insight_doc(insight_id, video_id, embedding, text_to_embed, {
        "video_id": video_id,
        "title": title if title else "제목 없음",
        "video_url": video_url,
        "created_at": published_at if published_at else "",
        "user_id": user_id if user_id else -1,
        "category": category if category else "그 외",
        **({"source": "instagram"} if is_reel else {}),
    })


def _insight_exists(db, insight_id: int) -> bool:
    from backend.core.db import get_conn
    return get_conn(db).execute("SELECT 1 FROM insights WHERE id = ?", (insight_id,)).fetchone() is not None


def _index_if_present(ctx: "JobContext", insight_id: int, video_id: str, title: str, analysis_result: str,
                      video_url: str, published_at: str | None, user_id: int | None, category: str | None) -> bool:
    """
    삭제와 경쟁해도 삭제된 분석의 색인을 되살리지 않음 (L4).
    임베딩 호출 전과 upsert 후에 행 존재를 확인하고, 그 사이 삭제됐다면 방금 쓴 Chroma 문서를 지운다.
    """
    if not _insight_exists(ctx.db, insight_id):
        return False
    _embed_and_upsert(insight_id, video_id, title, analysis_result, video_url, published_at, user_id, category)
    if not _insight_exists(ctx.db, insight_id):
        chroma.delete_insight_doc(insight_id, video_id)
        return False
    return True


def _wiki_step(ctx: JobContext, insight_id: int, user_id: int | None) -> str:
    import wiki

    row = ctx_conn(ctx).execute("SELECT wiki_extracted, video_id FROM insights WHERE id = ?", (insight_id,)).fetchone()
    if row is None:
        return "deleted"
    if row[0] == 1 or str(row[1]).startswith("ig:"):  # 릴스는 금융·시황용 위키 추출 대상이 아님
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
    from backend.services import analysis, insights
    from backend.services.transcript_core import get_transcript

    p = ctx.job["payload"]
    video_id, user_id = p["video_id"], ctx.job["user_id"]
    # URL 분석은 레거시와 같이 사용자가 입력한 URL을 저장, 구독 피드는 표준 URL
    video_url = p.get("video_url") or f"https://www.youtube.com/watch?v={video_id}"

    # 이미 분석된 영상은 LLM을 부르지 않고 끝냄 (L7). 재분석은 별도 작업(reanalyze)으로만 수행.
    if "saved" not in ctx.steps and "llm" not in ctx.steps:
        existing = insights.existing_insight_id(ctx.db, user_id, video_id)
        if existing:
            return {"insight_id": existing, "duplicate": True, "warnings": []}

    # 자막은 저장 전까지만 필요 — 저장 후에는 steps에서 제거하므로(L5) 재시도 시 다시 받지 않도록 saved 이전에만 확인
    if "saved" not in ctx.steps and "transcript" not in ctx.steps:
        ctx.progress("자막 추출 중")
        ctx.save({"transcript": get_transcript(video_id)}, "자막 추출 완료")

    if "llm" not in ctx.steps:
        ctx.progress("AI 분석 중")
        title, category, analysis_text, model_name = analysis.run_analysis(
            ctx.steps["transcript"], ctx.settings.google_api_key, p.get("model_option"), ctx.settings.qwen_api_key)
        ctx.save({"llm": {"title": title, "category": category, "analysis": analysis_text, "model": model_name}},
                 "AI 분석 완료")
    llm = ctx.steps["llm"]

    if p.get("fetch_meta") and "meta" not in ctx.steps:
        ctx.save({"meta": fetch_video_meta(ctx.db, user_id, video_id)})
    meta = ctx.steps.get("meta") or {}
    published_at = meta.get("published_at") if p.get("fetch_meta") else p.get("published_at")
    channel_title = meta.get("channel_title") if p.get("fetch_meta") else p.get("channel_title")

    if "saved" not in ctx.steps:
        ctx.check_lease()
        transcript = ctx.steps["transcript"]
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
            jobq.checkpoint_in(conn, ctx.job["id"], ctx.worker_id, {"saved": insight_id}, "저장 완료",
                               drop=("transcript",))
        ctx.steps["saved"] = insight_id
        ctx.steps.pop("transcript", None)
    insight_id = ctx.steps["saved"]

    warnings = []
    if "chroma" not in ctx.steps:
        try:
            _index_if_present(ctx, insight_id, video_id, llm["title"], llm["analysis"], video_url,
                              published_at, user_id, llm["category"])
            ctx.save({"chroma": True}, "검색 색인 완료")
        except jobq.LeaseLost:
            raise  # 일반 오류로 삼키지 않음 — 다른 워커가 이어받음 (H4)
        except Exception as e:  # 레거시와 동일하게 분석 자체는 성공 처리, 색인은 별도 재시도 작업
            warnings.append(f"chroma: {e}")
            jobq.enqueue(ctx.db, "index_insight", {"insight_id": insight_id}, user_id=user_id,
                         dedupe_key=f"index:{insight_id}", max_attempts=5)

    if "wiki" not in ctx.steps:
        try:
            ctx.save({"wiki": _wiki_step(ctx, insight_id, user_id)}, "위키 추출 완료")
        except jobq.LeaseLost:
            raise
        except Exception as e:  # extract_wiki_data가 wiki_extracted=-1 기록 (관리 탭에서 재추출)
            warnings.append(f"wiki: {e}")
            ctx.save({"wiki": "error"})

    return {"insight_id": insight_id, "title": llm["title"], "category": llm["category"],
            "model": llm["model"], "warnings": warnings}


# ---------------------------------------------------------------- analyze_reel (인스타그램 릴스)
def _reel_iso(ts) -> str | None:
    from datetime import datetime, timezone

    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else None
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def handle_analyze_reel(ctx: JobContext) -> dict:
    """
    비용 가드 순서: 중복 확인 → yt-dlp 메타 조회(길이) → 다운로드 → File API 업로드 → count_tokens → 상한/Dry-run → 생성 1회.
    성공·스킵·오류 어느 경우든 finally에서 원격 업로드 파일을 삭제하고, 임시 디렉터리(.mp4)는 컨텍스트가 정리한다.
    저장 이후 단계(saved/chroma)는 유튜브와 같은 멱등 구조.
    """
    import tempfile

    from google import genai

    from backend.services import instagram, insights, reel_analysis

    p = ctx.job["payload"]
    code, video_id, user_id = p["code"], p["video_id"], ctx.job["user_id"]
    url = instagram.canonical_url(code)
    high_res, dry_run = bool(p.get("high_res")), bool(p.get("dry_run"))
    settings = ctx.settings
    model = analysis_resolve(p.get("model_option"))
    if model.startswith("qwen"):
        raise ValueError("Qwen 모델은 영상 분석을 지원하지 않습니다.")

    # 1) 이미 분석된 릴스는 yt-dlp·Gemini를 부르지 않음
    if "saved" not in ctx.steps and "llm" not in ctx.steps:
        existing = insights.existing_insight_id(ctx.db, user_id, video_id)
        if existing:
            return {"insight_id": existing, "duplicate": True, "message": "이미 분석한 릴스입니다.", "warnings": []}

    if "llm" not in ctx.steps:
        # 2) 다운로드 전 메타데이터 조회 → 길이 초과면 즉시 중단
        if "probe" not in ctx.steps:
            ctx.progress("릴스 정보 조회 중")
            ctx.save({"probe": instagram.probe(url)}, "릴스 정보 조회 완료")
        meta = ctx.steps["probe"]
        duration = meta.get("duration")
        if duration is not None and duration >= settings.reel_max_duration_s:
            return {"skipped": "too_long", "duration": duration, "message": "3분 이상 영상으로 자동 스킵됨"}

        caption = meta.get("description") or ""
        client = genai.Client(api_key=settings.google_api_key)
        remote_name = None
        try:
            with tempfile.TemporaryDirectory(prefix="reel_") as tmp:
                ctx.check_lease()
                ctx.progress("영상 다운로드 중")
                dl = instagram.download(url, tmp)
                # 인스타는 probe에 길이가 없는 경우가 있음 → 다운로드 결과로 보완하고, 초과면 업로드 전에 중단
                if duration is None:
                    duration = dl.get("duration")
                    if duration is not None and duration >= settings.reel_max_duration_s:
                        return {"skipped": "too_long", "duration": duration, "message": "3분 이상 영상으로 자동 스킵됨"}
                ctx.check_lease()
                ctx.progress("Gemini 업로드 중")
                f = reel_analysis.upload_and_wait(client, dl["path"])
                remote_name = getattr(f, "name", None)

                # 3) 생성 전 count_tokens 사전 검증
                ctx.check_lease()
                ctx.progress("예상 토큰 계산 중")
                tk = reel_analysis.count_reel_tokens(client, model, f, caption, duration, high_res)
                limit = settings.max_reel_input_tokens
                info = {"duration": duration, "tokens": tk["counted"], "guard_tokens": tk["guard"], "limit": limit,
                        "media_resolution": "high" if high_res else "medium"}
                print(f"[REEL COUNT] {video_id} model={model} {info}")
                if dry_run:
                    return {**info, "dry_run": True, "model": model,
                            "message": f"예상 입력 토큰 {tk['counted']:,}"
                                       + (f" (고해상도 보정 {tk['guard']:,})" if high_res else "")
                                       + f" / 영상 길이 {duration if duration is not None else '?'}초 · 상한 {limit:,} (생성 호출 없음)"}
                if tk["guard"] > limit:
                    return {**info, "skipped": "token_limit",
                            "message": f"예상 토큰 초과로 스킵 ({tk['guard']:,} > {limit:,})"}

                # 4) 생성 (유일한 과금 지점)
                ctx.check_lease()
                ctx.progress("AI 분석 중")
                text, usage = reel_analysis.generate(client, model, f, caption, high_res)
                title = reel_analysis.parse_title(text)
                ctx.save({"llm": {"title": title, "category": reel_analysis.REEL_CATEGORY, "analysis": text, "model": model,
                                  "media_meta": {"source": "instagram", **info, **usage, "audio": dl["has_audio"]}}},
                         "AI 분석 완료")
        finally:
            reel_analysis.delete_file(client, remote_name)
    llm = ctx.steps["llm"]
    meta = ctx.steps.get("probe") or {}
    caption = meta.get("description") or ""
    uploader = meta.get("uploader")
    channel_title = f"Instagram · @{uploader}" if uploader else "Instagram"
    published_at = _reel_iso(meta.get("timestamp"))

    if "saved" not in ctx.steps:
        ctx.check_lease()
        with transaction(ctx.db) as conn:
            cur = conn.execute("""
                INSERT INTO insights (video_id, video_url, title, transcript, analysis_result, user_id, published_at, category,
                                      channel_title, model_name, wiki_extracted, media_meta_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """, (video_id, url, llm["title"], caption, llm["analysis"], user_id, published_at, llm["category"],
                  channel_title, llm["model"], json.dumps(llm["media_meta"], ensure_ascii=False)))
            insight_id = cur.lastrowid
            conn.execute("INSERT INTO insights_fts(rowid, title, analysis_result, transcript) VALUES (?, ?, ?, ?)",
                         (insight_id, llm["title"], llm["analysis"], caption))
            conn.execute("INSERT OR IGNORE INTO read_insights (user_id, insight_id) VALUES (?, ?)", (user_id, insight_id))
            jobq.checkpoint_in(conn, ctx.job["id"], ctx.worker_id, {"saved": insight_id}, "저장 완료")
        ctx.steps["saved"] = insight_id
    insight_id = ctx.steps["saved"]

    warnings = []
    if "chroma" not in ctx.steps:
        try:
            _index_if_present(ctx, insight_id, video_id, llm["title"], llm["analysis"], url, published_at, user_id,
                              llm["category"])
            ctx.save({"chroma": True}, "검색 색인 완료")
        except jobq.LeaseLost:
            raise
        except Exception as e:
            warnings.append(f"chroma: {e}")
            jobq.enqueue(ctx.db, "index_insight", {"insight_id": insight_id}, user_id=user_id,
                         dedupe_key=f"index:{insight_id}", max_attempts=5)
    mm = llm["media_meta"]
    return {"insight_id": insight_id, "title": llm["title"], "category": llm["category"], "model": llm["model"],
            "duration": mm.get("duration"), "prompt_tokens": mm.get("prompt_tokens"),
            "output_tokens": mm.get("output_tokens"), "warnings": warnings}


def analysis_resolve(option: str | None) -> str:
    from backend.services import analysis

    return analysis.resolve_model(option)


# ---------------------------------------------------------------- reanalyze
def handle_reanalyze(ctx: JobContext) -> dict:
    """레거시 재분석과 동일하게 행을 덮어쓰고, 추가로 FTS·Chroma 색인을 갱신 (ADR-009).
    재분석 도중 사용자가 삭제하면 색인을 되살리지 않고 종료한다 (L4)."""
    from backend.services import analysis
    from backend.services.transcript_core import get_transcript

    p = ctx.job["payload"]
    insight_id, user_id = p["insight_id"], ctx.job["user_id"]
    row = ctx_conn(ctx).execute("SELECT video_id, video_url, published_at, title, analysis_result, transcript "
                                "FROM insights WHERE id = ? AND user_id = ?", (insight_id, user_id)).fetchone()
    if not row:
        if "llm" in ctx.steps or "saved" in ctx.steps:
            return {"insight_id": insight_id, "skipped": "deleted"}  # 처리 중 삭제됨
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
        ctx.check_lease()
        with transaction(ctx.db) as conn:
            cur = conn.execute("SELECT title, analysis_result, transcript FROM insights WHERE id = ? AND user_id = ?",
                               (insight_id, user_id)).fetchone()
            if cur is None:  # LLM 호출 중 삭제됨 → FTS 행을 만들지 않음
                jobq.checkpoint_in(conn, ctx.job["id"], ctx.worker_id, {"saved": False}, "삭제된 분석")
                ctx.steps["saved"] = False
                return {"insight_id": insight_id, "skipped": "deleted"}
            conn.execute("INSERT INTO insights_fts(insights_fts, rowid, title, analysis_result, transcript) VALUES('delete', ?, ?, ?, ?)",
                         (insight_id, cur["title"], cur["analysis_result"], cur["transcript"]))
            conn.execute("UPDATE insights SET title = ?, category = ?, analysis_result = ?, model_name = ? WHERE id = ?",
                         (llm["title"], llm["category"], llm["analysis"], llm["model"], insight_id))
            conn.execute("INSERT INTO insights_fts(rowid, title, analysis_result, transcript) VALUES (?, ?, ?, ?)",
                         (insight_id, llm["title"], llm["analysis"], cur["transcript"]))
            jobq.checkpoint_in(conn, ctx.job["id"], ctx.worker_id, {"saved": True}, "저장 완료")
        ctx.steps["saved"] = True
    if ctx.steps["saved"] is False:
        return {"insight_id": insight_id, "skipped": "deleted"}

    if "chroma" not in ctx.steps:
        _index_if_present(ctx, insight_id, row["video_id"], llm["title"], llm["analysis"], row["video_url"],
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
    if not _index_if_present(ctx, row["id"], row["video_id"], row["title"], row["analysis_result"], row["video_url"],
                             row["published_at"], row["user_id"], row["category"]):
        return {"skipped": "deleted"}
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


# ---------------------------------------------------------------- 시세 수집 (통합 자산관리 Phase 1)
def handle_market_collect(ctx: JobContext) -> dict:
    from backend.market import runner

    return runner.run_job(ctx)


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
    "analyze_reel": handle_analyze_reel,
    "reanalyze": handle_reanalyze,
    "index_insight": handle_index_insight,
    "delete_index": handle_delete_index,
    "extract_wiki": handle_extract_wiki,
    "generate_newspaper": handle_generate_newspaper,
    "fetch_stock": handle_fetch_stock,
    "scheduled_stock_fetch": handle_scheduled_stock_fetch,
    "market_collect": handle_market_collect,
}
