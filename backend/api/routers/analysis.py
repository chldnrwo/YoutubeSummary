"""분석 제출, 작업 상태(조회·SSE), 구독 피드"""
from __future__ import annotations

import asyncio
import json
import time
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from backend.api.deps import current_user, get_app_settings, not_found
from backend.api.routers.insights import _check_model
from backend.core.config import Settings
from backend.services import analysis, feed, insights, instagram
from backend.services import jobs as jobq
from backend.services.auth import SessionUser
from backend.services.transcript_core import extract_video_id

router = APIRouter(tags=["analysis"])


@router.get("/api/analysis/models")
def models(user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    return {"options": analysis.available_options(bool(settings.qwen_api_key)), "default": analysis.DEFAULT_MODEL_OPTION}


class AnalyzeIn(BaseModel):
    url: str | None = None          # URL 분석 화면
    video_id: str | None = None     # 구독 피드 카드
    model: str = analysis.DEFAULT_MODEL_OPTION
    high_res: bool = False          # 인스타 릴스: 고해상도 OCR (media_resolution high)
    dry_run: bool = False           # 인스타 릴스: 토큰만 사전 확인 (생성 호출 없음)


def _submit_reel(body: AnalyzeIn, url: str, user: SessionUser, settings: Settings):
    """인스타 릴스 제출. 정규화(shortcode) → 중복 확인 → 작업 등록. 영상 조회·다운로드는 Worker에서."""
    if body.model.startswith("qwen"):
        raise HTTPException(422, "Qwen 모델은 영상 분석을 지원하지 않습니다. Gemini 모델을 선택하세요.")
    code = instagram.parse_instagram_url(url)
    if not code and instagram.is_share_url(url):
        resolved = instagram.resolve_share_url(url)
        code = instagram.parse_instagram_url(resolved) if resolved else None
        if not code:
            raise HTTPException(422, "인스타 공유 링크를 풀 수 없습니다. 릴스 주소(instagram.com/reel/...)를 직접 입력해주세요.")
    if not code:
        raise HTTPException(422, "올바른 Instagram 릴스 URL 형식이 아닙니다. (instagram.com/reel/…, /reels/…, /p/…)")
    video_id = instagram.video_id_of(code)
    existing = insights.existing_insight_id(settings.db_path, user.user_id, video_id)
    if existing:  # yt-dlp·Gemini를 호출하지 않고 기존 분석 안내
        raise HTTPException(409, detail={"code": "already_analyzed", "insight_id": existing,
                                         "message": "이미 분석한 릴스입니다. 기존 분석을 표시합니다."})
    payload = {"code": code, "video_id": video_id, "model_option": body.model, "high_res": body.high_res,
               "dry_run": body.dry_run}
    key = f"analyze:{user.user_id}:{video_id}" + (":dry" if body.dry_run else "")
    # 재시도는 영상 재다운로드·재업로드 비용으로 이어지므로 최대 2회 시도
    job_id, created = jobq.enqueue(settings.db_path, "analyze_reel", payload, user_id=user.user_id,
                                   dedupe_key=key, max_attempts=2)
    return {"job_id": job_id, "created": created, "video_id": video_id}


@router.post("/api/analysis")
def submit(body: AnalyzeIn, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    """
    즉시 job_id 반환(블로킹 없음). 같은 영상이 대기·실행 중이면 기존 작업을 반환합니다.
    - url: 레거시 URL 분석과 동일 — 입력 URL 저장, 채널·게시일은 YouTube API/oEmbed로 조회, 저장 후 읽음 처리
    - video_id: 레거시 구독 피드와 동일 — 표준 URL, 채널·게시일은 서버의 피드 캐시 값 사용(클라이언트 값 미신뢰)
    """
    _check_model(body.model, settings)
    if body.url and instagram.is_instagram_host(body.url):
        return _submit_reel(body, body.url.strip(), user, settings)
    if body.url:
        video_id = extract_video_id(body.url.strip())
        if not video_id:
            raise HTTPException(422, "올바른 YouTube 또는 Instagram 릴스 URL 형식이 아닙니다.")
        payload = {"video_id": video_id, "video_url": body.url.strip(), "fetch_meta": True, "mark_read": True,
                   "model_option": body.model}
    elif body.video_id:
        video_id = body.video_id
        cached = feed.get_cached(settings.db_path, user.user_id)
        meta = next((v for v in (cached[0] if cached else []) if v.get("video_id") == video_id), None)
        if meta is None:
            raise HTTPException(422, "구독 피드에 없는 영상입니다. URL 분석을 이용해주세요.")
        payload = {"video_id": video_id, "published_at": meta.get("published_at"),
                   "channel_title": meta.get("channel_title"), "model_option": body.model}
    else:
        raise HTTPException(422, "url 또는 video_id가 필요합니다.")
    # 이미 분석한 영상은 새로 만들지 않고 기존 분석을 알려줌. 다시 분석하려면 상세 화면의 '재분석'(reanalyze)을 사용.
    existing = insights.existing_insight_id(settings.db_path, user.user_id, video_id)
    if existing:
        raise HTTPException(409, detail={"code": "already_analyzed", "insight_id": existing,
                                         "message": "이미 분석한 영상입니다. 다시 분석하려면 분석 상세 화면에서 재분석을 사용하세요."})
    job_id, created = jobq.enqueue(settings.db_path, "analyze_video", payload, user_id=user.user_id,
                                   dedupe_key=f"analyze:{user.user_id}:{video_id}")
    return {"job_id": job_id, "created": created, "video_id": video_id}


# ---------------------------------------------------------------- 작업
@router.get("/api/jobs")
def list_jobs(active: bool = False, limit: int = Query(50, ge=1, le=200),
              user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    return {"items": jobq.list_jobs(settings.db_path, user.user_id, active_only=active, limit=limit)}


@router.get("/api/jobs/stream")
async def stream_jobs(request: Request, user: SessionUser = Depends(current_user),
                      settings: Settings = Depends(get_app_settings)):
    """SSE: 내 작업의 상태 변화(updated_at 기준)를 0.5초 간격으로 전달. 프로세스 간 공유(DB) 기반.
    각 이벤트에 id(=updated_at)를 붙여, 연결이 끊겼다 자동 재연결되면 브라우저가 보내는 Last-Event-ID 이후의
    변경을 이어서 전달한다 (끊긴 동안의 완료 이벤트 유실 방지, L1)."""
    last_id = request.headers.get("last-event-id")
    try:
        resume = float(last_id) if last_id else None
    except ValueError:
        resume = None

    async def gen():
        since = resume if resume is not None else time.time() - 1
        last_ping = time.time()
        yield "retry: 3000\n\n"
        while not await request.is_disconnected():
            rows = await run_in_threadpool(jobq.list_jobs, settings.db_path, user.user_id, False, 50, since)
            for job in reversed(rows):
                since = max(since, job["updated_at"] or since)
                yield f"id: {job['updated_at']!r}\nevent: job\ndata: {json.dumps(job, ensure_ascii=False)}\n\n"
            if time.time() - last_ping > 15:
                last_ping = time.time()
                yield ": ping\n\n"
            await asyncio.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.get("/api/jobs/{job_id}")
def get_job(job_id: int, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    job = jobq.get_job(settings.db_path, user.user_id, job_id)
    if job is None:
        raise not_found("작업")
    return job


@router.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: int, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    if not jobq.cancel(settings.db_path, user.user_id, job_id):
        raise HTTPException(409, "대기 중인 작업만 취소할 수 있습니다.")
    return {"ok": True}


# ---------------------------------------------------------------- 구독 피드
@router.get("/api/feed")
def get_feed(days: int = 7, user: SessionUser = Depends(current_user),
             settings: Settings = Depends(get_app_settings)):
    """캐시를 즉시 반환. 캐시가 없거나 오래되면 백그라운드 갱신 작업을 등록(중복 등록 없음). days: 3/7/14/30"""
    if days not in (3, 7, 14, 30):
        raise HTTPException(422, "days는 3, 7, 14, 30 중 하나입니다.")
    db, uid = settings.db_path, user.user_id
    cached = feed.get_cached(db, uid)
    refresh_job, refresh_error = None, None
    if cached is None or time.time() - cached[1] > feed.STALE_AFTER_S:
        # 직전 갱신이 실패했다면(할당량 소진·로그인 만료 등) 자동 재등록하지 않음 → 폴링과 맞물린 무한 재시도 방지.
        # 사용자가 🔄 새로고침(POST /api/feed/refresh)을 누르면 다시 시도.
        last = jobq.latest_job(db, uid, "refresh_feed")
        if last and last["status"] == "error" and time.time() - (last["updated_at"] or 0) < feed.STALE_AFTER_S:
            refresh_error = last["error"] or "구독 피드를 불러오지 못했습니다."
        else:
            refresh_job, _ = jobq.enqueue(db, "refresh_feed", {}, user_id=uid, dedupe_key=f"feed:{uid}", max_attempts=2)
    videos = feed.filter_videos(cached[0], days, insights.hidden_ids(db, uid)) if cached else []
    done = feed.analyzed_insight_ids(db, uid)
    job_status = jobq.active_video_status(db, uid)
    for v in videos:
        iid = done.get(v["video_id"])
        v["status"] = "done" if iid is not None else job_status.get(v["video_id"])
        v["insight_id"] = iid
    return {"videos": videos, "fetched_at": cached[1] if cached else None, "refresh_job_id": refresh_job,
            "refresh_error": refresh_error}


@router.post("/api/feed/refresh")
def refresh_feed(user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    job_id, created = jobq.enqueue(settings.db_path, "refresh_feed", {}, user_id=user.user_id,
                                   dedupe_key=f"feed:{user.user_id}", max_attempts=2)
    return {"job_id": job_id, "created": created}


class HideIn(BaseModel):
    video_id: str


@router.post("/api/feed/hidden")
def hide(body: HideIn, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    insights.hide_video(settings.db_path, user.user_id, body.video_id)
    return {"ok": True}


@router.delete("/api/feed/hidden/{video_id}")
def unhide(video_id: str, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    insights.unhide_video(settings.db_path, user.user_id, video_id)
    return {"ok": True}
