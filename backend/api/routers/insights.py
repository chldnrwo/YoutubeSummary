from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from backend.api.deps import current_user, get_app_settings, not_found
from backend.core.config import Settings
from backend.services import analysis, insights, instagram
from backend.services import jobs as jobq
from backend.services.auth import SessionUser

router = APIRouter(prefix="/api/insights", tags=["insights"])


def _parse_cursor(cursor: str | None) -> tuple[str, int] | None:
    if not cursor:
        return None
    try:
        ts, _, iid = cursor.rpartition("|")
        return ts, int(iid)
    except ValueError:
        return None


@router.get("")
def list_insights(bucket: Literal["all", "today", "week", "past"] = "all", cursor: str | None = None,
                  limit: int = Query(50, ge=1, le=200), q: str | None = None, category: str | None = None,
                  user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    """본문 제외 목록. bucket은 레거시 사이드바 그룹(오늘 24h / 금주 7일 / 과거, UTC)."""
    b = insights.bucket_counts(settings.db_path, user.user_id)
    since, until = {"all": (None, None), "today": (b["since_today"], None),
                    "week": (b["since_week"], b["since_today"]), "past": (None, b["since_week"])}[bucket]
    items, nxt = insights.list_page(settings.db_path, user.user_id, limit, _parse_cursor(cursor), since, until, q, category)
    return {"items": items, "next_cursor": f"{nxt[0]}|{nxt[1]}" if nxt else None}


@router.get("/counts")
def counts(user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    b = insights.bucket_counts(settings.db_path, user.user_id)
    return {"today": b["today"], "week": b["week"], "past": b["past"]}


@router.get("/{insight_id}")
def detail(insight_id: int, transcript_preview: bool = False, user: SessionUser = Depends(current_user),
           settings: Settings = Depends(get_app_settings)):
    d = insights.get_insight(settings.db_path, user.user_id, insight_id, include_transcript=transcript_preview)
    if d is None:
        raise not_found("분석")
    if transcript_preview:  # 레거시 URL 분석의 '추출된 자막 보기'(앞 3000자)
        t = d.pop("transcript", None) or ""
        d["transcript_preview"] = t[:3000] + ("..." if len(t) > 3000 else "")
    if instagram.is_reel_video_id(d["video_id"]):
        d["source"] = "instagram"
        d["thumbnail_url"] = None
        try:
            d["media_meta"] = json.loads(d.pop("media_meta_json", None) or "{}")
        except ValueError:
            d["media_meta"] = {}
    else:
        d["source"] = "youtube"
        d["thumbnail_url"] = f"https://img.youtube.com/vi/{d['video_id']}/hqdefault.jpg"
    d.pop("media_meta_json", None)
    return d


@router.delete("/{insight_id}")
def delete(insight_id: int, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    deleted = insights.delete_insight(settings.db_path, user.user_id, insight_id)
    if deleted is None:
        raise not_found("분석")
    jobq.enqueue(settings.db_path, "delete_index", {"insight_id": deleted["id"], "video_id": deleted["video_id"]},
                 user_id=user.user_id, dedupe_key=f"delete_index:{deleted['id']}", max_attempts=5)
    return {"ok": True}


@router.post("/{insight_id}/read")
def mark_read(insight_id: int, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    if not insights.mark_read(settings.db_path, user.user_id, insight_id):
        raise not_found("분석")
    return {"ok": True}


@router.post("/read-all")
def mark_all_read(user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    insights.mark_all_read(settings.db_path, user.user_id)
    return {"ok": True}


class ReanalyzeIn(BaseModel):
    model: str = analysis.DEFAULT_MODEL_OPTION


@router.post("/{insight_id}/reanalyze")
def reanalyze(insight_id: int, body: ReanalyzeIn, user: SessionUser = Depends(current_user),
              settings: Settings = Depends(get_app_settings)):
    row = insights.get_insight(settings.db_path, user.user_id, insight_id)
    if row is None:
        raise not_found("분석")
    if instagram.is_reel_video_id(row["video_id"]):  # 영상 재다운로드·재업로드 비용 방지 — 삭제 후 URL로 재제출
        from fastapi import HTTPException
        raise HTTPException(409, "인스타 릴스는 재분석을 지원하지 않습니다. 삭제 후 URL로 다시 제출하세요.")
    _check_model(body.model, settings)
    job_id, created = jobq.enqueue(settings.db_path, "reanalyze", {"insight_id": insight_id, "model_option": body.model},
                                   user_id=user.user_id, dedupe_key=f"reanalyze:{user.user_id}:{insight_id}")
    return {"job_id": job_id, "created": created}


def _check_model(option: str, settings: Settings) -> None:
    from fastapi import HTTPException

    keys = {o["key"] for o in analysis.available_options(bool(settings.qwen_api_key))}
    if option not in keys:
        raise HTTPException(422, "사용할 수 없는 분석 모델입니다.")
