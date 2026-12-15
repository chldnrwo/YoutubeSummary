from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from backend.api.deps import get_app_settings
from backend.core.config import Settings
from backend.services import auth

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _set_session_cookie(response: Response, settings: Settings, session_id: str) -> None:
    response.set_cookie(auth.SESSION_COOKIE, session_id, max_age=auth.SESSION_DAYS * 86400, httponly=True,
                        samesite="lax", secure=settings.cookie_secure, path="/")


@router.get("/me")
def me(request: Request, settings: Settings = Depends(get_app_settings)):
    user = auth.user_from_cookies(settings.db_path, request.cookies, is_allowed=settings.login_allowed)
    if user is None:
        return {"authenticated": False, "dev_login": settings.dev_login}
    if not settings.login_allowed(user.channel_id):
        return {"authenticated": False, "dev_login": settings.dev_login, "not_allowed": True}
    auth.touch(settings.db_path, user.session_id)
    return {"authenticated": True, "user": {"id": user.user_id, "name": user.name, "profile_image": user.profile_image,
                                            "channel_id": user.channel_id, "is_admin": settings.is_admin(user.channel_id)}}


@router.get("/login")
def login(response: Response, settings: Settings = Depends(get_app_settings)):
    """Google 인증 URL. redirect_uri = 사이트 루트(레거시와 동일, Google Console 등록값 재사용)"""
    try:
        url, state = auth.start_login(settings.db_path, settings.public_origin.rstrip("/"))
    except auth.AuthError as e:
        raise HTTPException(503, str(e))
    response.set_cookie(auth.OAUTH_STATE_COOKIE, state, max_age=600, httponly=True, samesite="lax",
                        secure=settings.cookie_secure, path="/")
    return {"url": url}


class CallbackIn(BaseModel):
    code: str
    state: str


@router.post("/callback")
def callback(body: CallbackIn, request: Request, response: Response, settings: Settings = Depends(get_app_settings)):
    try:
        session_id = auth.finish_login(settings.db_path, settings.public_origin.rstrip("/"), body.code, body.state,
                                       request.cookies.get(auth.OAUTH_STATE_COOKIE), is_allowed=settings.login_allowed)
    except auth.NotAllowedError as e:
        response.delete_cookie(auth.OAUTH_STATE_COOKIE, path="/")
        raise HTTPException(403, str(e))
    except auth.AuthError as e:
        response.delete_cookie(auth.OAUTH_STATE_COOKIE, path="/")
        raise HTTPException(400, str(e))
    response.delete_cookie(auth.OAUTH_STATE_COOKIE, path="/")
    _set_session_cookie(response, settings, session_id)
    return {"ok": True}


@router.post("/logout")
def logout(request: Request, response: Response, settings: Settings = Depends(get_app_settings)):
    for sid in auth.request_session_ids(request.cookies):  # 신규·레거시 쿠키의 세션을 모두 종료
        auth.logout(settings.db_path, sid)
    response.delete_cookie(auth.SESSION_COOKIE, path="/")
    if request.cookies.get(auth.LEGACY_SESSION_COOKIE):
        # 레거시 쿠키는 JS 쿠키 매니저가 만든 non-httpOnly 쿠키라 서버가 지울 수 있음 (세션 행도 삭제했으므로 무효)
        response.delete_cookie(auth.LEGACY_SESSION_COOKIE, path="/")
    return {"ok": True}


class DevLoginIn(BaseModel):
    user_id: int = 1


@router.post("/dev-login", include_in_schema=False)
def dev_login(body: DevLoginIn, response: Response, settings: Settings = Depends(get_app_settings)):
    """개발·E2E 전용. production이거나 DEV_LOGIN=1이 아니면 404."""
    if not settings.dev_login or settings.is_production:
        raise HTTPException(404)
    from backend.services import insights

    if insights.get_user(settings.db_path, body.user_id) is None:
        raise HTTPException(404)
    _set_session_cookie(response, settings, auth.create_dev_session(settings.db_path, body.user_id))
    return {"ok": True}
