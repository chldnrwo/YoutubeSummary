from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from backend.api.deps import current_user, get_app_settings, not_found
from backend.core.config import Settings
from backend.services import jobs as jobq
from backend.services import wiki_api
from backend.services.auth import SessionUser

router = APIRouter(prefix="/api/wiki", tags=["wiki"])
Period = Literal["all", "1d", "3d", "7d", "30d", "90d"]  # all = 레거시 "전체"


@router.get("/entities")
def entities(type: Literal["COMPANY", "PERSON", "TOPIC"] | None = None, search: str | None = None,
             period: Period | None = "30d", limit: int = Query(100, ge=1, le=500),
             user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    """레거시 기본값: 기간 '최근 30일', 100건"""
    return {"items": wiki_api.entities(settings.db_path, user.user_id, type, search, period, limit)}


@router.get("/entities/{entity_id}")
def entity(entity_id: int, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    d = wiki_api.entity_detail(settings.db_path, user.user_id, entity_id)
    if d is None:
        raise not_found("엔터티")
    return d


@router.get("/claims")
def claims(channel: str | None = None, period: Period | None = "30d",
           sentiment: Literal["BULLISH", "BEARISH", "NEUTRAL"] | None = None,
           user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    return {"items": wiki_api.claims(settings.db_path, user.user_id, channel, period, sentiment)}


@router.get("/claim-channels")
def claim_channels(user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    return {"items": wiki_api.claim_channels(settings.db_path, user.user_id)}


@router.get("/channels")
def channels(user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    return {"items": wiki_api.channel_summary(settings.db_path, user.user_id)}


@router.get("/stats")
def stats(user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    return wiki_api.stats(settings.db_path, user.user_id)


@router.post("/retry-failed")
def retry_failed(user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    """레거시: 실패 항목을 화면에서 순차 재추출 → 신규: 항목별 작업 등록(중복 없음)"""
    ids = wiki_api.failed_insight_ids(settings.db_path, user.user_id)
    jobs = [jobq.enqueue(settings.db_path, "extract_wiki", {"insight_id": iid}, user_id=user.user_id,
                         dedupe_key=f"wiki:{iid}")[0] for iid in ids]
    return {"job_ids": jobs}


class MergeIn(BaseModel):
    keep_id: int
    remove_id: int


@router.post("/merge")
def merge(body: MergeIn, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    if body.keep_id == body.remove_id:
        raise HTTPException(422, "같은 엔터티는 병합할 수 없습니다.")
    if not wiki_api.merge(settings.db_path, user.user_id, body.keep_id, body.remove_id):
        raise not_found("엔터티")
    return {"ok": True}
