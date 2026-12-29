"""내 신문, 요약 데이터, 팩트시트, 헬스체크"""
from __future__ import annotations

from datetime import date
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from backend.api.deps import admin_user, current_user, get_app_settings
from backend.core.config import Settings
from backend.services import analysis, insights, newspapers
from backend.services import jobs as jobq
from backend.services.auth import SessionUser

router = APIRouter(prefix="/api", tags=["misc"])


@router.get("/health")
def health(settings: Settings = Depends(get_app_settings)):
    return {"ok": True, "env": settings.app_env, "llm_mode": settings.llm_mode,
            "access_configured": settings.access_configured}


@router.get("/newspapers")
def list_newspapers(user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    return {"items": newspapers.list_newspapers(settings.db_path, user.user_id)}


class NewspaperIn(BaseModel):
    start: date
    end: date


@router.post("/newspapers")
def publish(body: NewspaperIn, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    if body.start > body.end:
        raise HTTPException(422, "시작일이 종료일보다 늦습니다.")
    job_id, created = jobq.enqueue(settings.db_path, "generate_newspaper",
                                   {"start": body.start.isoformat(), "end": body.end.isoformat()}, user_id=user.user_id,
                                   dedupe_key=f"newspaper:{user.user_id}:{body.start}:{body.end}")
    return {"job_id": job_id, "created": created}


@router.get("/summary")
def summary(days: int = 3,
            start_date: date | None = None,
            end_date: date | None = None,
            channels: list[str] | None = Query(None),
            source: Literal["youtube", "instagram", "all"] = "youtube",
            user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    """레거시 '요약 데이터' 화면: 최근 N일(3/7/14/28) 또는 직접 지정 기간(start_date~end_date, KST 날짜 기준) 저장분, 채널 필터, 내보내기 텍스트(full_text) 동일 포맷.
    source 기본값은 youtube(인스타 릴스 제외), instagram/all로 전환"""
    if start_date is not None or end_date is not None:
        if start_date is None or end_date is None:
            raise HTTPException(422, "시작일과 종료일을 모두 입력해 주세요.")
        if start_date > end_date:
            raise HTTPException(422, "시작일이 종료일보다 늦습니다.")
        return insights.summary_data(settings.db_path, user.user_id, channels=channels, source=source,
                                     start_date=start_date, end_date=end_date)
    if days not in (3, 7, 14, 28):
        raise HTTPException(422, "days는 3, 7, 14, 28 중 하나입니다.")
    return insights.summary_data(settings.db_path, user.user_id, days, channels, source=source)


@router.get("/settings/factsheet")
def get_factsheet(user: SessionUser = Depends(current_user)):
    return {"content": analysis.load_factsheet()}


class FactsheetIn(BaseModel):
    content: str = Field(max_length=20000)


@router.put("/settings/factsheet")
def put_factsheet(body: FactsheetIn, user: SessionUser = Depends(admin_user)):
    """레거시와 동일: 전역 파일 1개(분석 프롬프트에 포함). 모든 사용자의 분석에 영향을 주므로 관리자만 변경 가능(L8). 키 입력 UI는 제거(서버 설정만 사용 — ADR-009)."""
    analysis.save_factsheet(body.content)
    return {"ok": True}
