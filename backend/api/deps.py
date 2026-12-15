"""공통 의존성: 설정, 로그인 사용자(세션 쿠키 → user_id), 오류 변환"""
from __future__ import annotations

from fastapi import Depends, HTTPException, Request

from backend.core.config import Settings
from backend.services import auth


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def current_user(request: Request, settings: Settings = Depends(get_app_settings)) -> auth.SessionUser:
    """
    모든 사용자 데이터 접근의 유일한 user_id 출처. 경로·본문의 user_id는 사용하지 않습니다.
    로그인하지 않았으면 401 (레거시 클로킹 정책: 비로그인 시 기능 노출 없음).
    """
    user = auth.user_from_cookies(settings.db_path, request.cookies, is_allowed=settings.login_allowed)
    if user is None:
        raise HTTPException(status_code=401, detail="로그인이 필요합니다.")
    if not settings.login_allowed(user.channel_id):  # 허용 목록에서 제외된 계정의 기존 세션도 차단 (L8)
        raise HTTPException(status_code=403, detail="이 계정은 사용이 허용되지 않았습니다.")
    return user


def admin_user(user: auth.SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)) -> auth.SessionUser:
    """전역 설정 변경 권한 (L8)"""
    if not settings.is_admin(user.channel_id):
        raise HTTPException(status_code=403, detail="관리자만 변경할 수 있습니다.")
    return user


def not_found(what: str = "리소스") -> HTTPException:
    """타 사용자 리소스와 존재하지 않는 리소스를 구분하지 않음 (존재 여부 노출 방지)"""
    return HTTPException(status_code=404, detail=f"{what}를 찾을 수 없습니다.")
