from __future__ import annotations

import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from backend.api.deps import current_user, get_app_settings, not_found
from backend.core.config import Settings
from backend.services import rag_store, rag_stream
from backend.services.auth import SessionUser

router = APIRouter(prefix="/api/rag", tags=["rag"])


@router.get("/sessions")
def sessions(user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    return {"items": rag_store.list_sessions(settings.db_path, user.user_id)}


@router.delete("/sessions/{session_id}")
def delete_session(session_id: int, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    if not rag_store.delete_session(settings.db_path, user.user_id, session_id):
        raise not_found("대화")
    return {"ok": True}


@router.get("/sessions/{session_id}/messages")
def messages(session_id: int, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    if not rag_store.owns_session(settings.db_path, user.user_id, session_id):
        raise not_found("대화")
    return {"items": rag_store.history(settings.db_path, user.user_id, session_id, 50)}


@router.delete("/sessions/{session_id}/messages")
def clear(session_id: int, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    if not rag_store.owns_session(settings.db_path, user.user_id, session_id):
        raise not_found("대화")
    rag_store.clear_history(settings.db_path, user.user_id, session_id)
    return {"ok": True}


class AskIn(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    session_id: int | None = None
    category: Literal["경제", "IT", "문화", "그 외"] | None = None
    period: Literal["7d", "14d", "30d"] | None = None


@router.post("/ask")
def ask(body: AskIn, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    """SSE(text/event-stream): stage → delta* → done | error. 검색·모델·프롬프트는 원본 RAGAgent 그대로."""
    if body.session_id is not None and not rag_store.owns_session(settings.db_path, user.user_id, body.session_id):
        raise not_found("대화")
    if not settings.google_api_key:
        raise HTTPException(503, "API 키가 설정되지 않았습니다.")

    def gen():
        for ev in rag_stream.ask_stream(settings.db_path, settings.chroma_path, settings.google_api_key, user.user_id,
                                        body.query.strip(), body.session_id, body.category, body.period):
            yield f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
