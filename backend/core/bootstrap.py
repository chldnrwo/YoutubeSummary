"""
프로세스 공통 초기화 (API·Worker 공용)

- 스키마 마이그레이션
- LLM mock 설치(LLM_MODE=mock) 또는 구 SDK 전역 키 설정(프로세스 단위 단일 키 — ADR-008)
- 생성된 원본 모듈(*_core)의 경로 전역을 이 프로세스 설정으로 다시 바인딩
  (원본 함수가 모듈 전역 DB_PATH/CONFIG_PATH를 참조하므로, 테스트·다른 설정에서도 일관되게)
- Chroma 공유 클라이언트와 Frozen 검색 경로 리다이렉트
"""
from __future__ import annotations

from backend.core.config import Settings
from backend.core.migrations import migrate


def bind_module_paths(settings: Settings) -> None:
    from backend.services import analysis_core, market_fetch_core, transcript_core, youtube_core

    for mod in (analysis_core, market_fetch_core, transcript_core, youtube_core):
        mod.DB_PATH = settings.db_path
        mod.CONFIG_PATH = settings.config_path
    youtube_core.CLIENT_SECRET_PATH = settings.config_path.parent / 'client_secret.json'


def bootstrap(settings: Settings) -> None:
    from backend.core import chroma, llm_mock

    migrate(settings.db_path)
    bind_module_paths(settings)
    if settings.llm_mode == "mock":
        llm_mock.install()
    else:
        import google.generativeai as genai
        if settings.google_api_key:
            genai.configure(api_key=settings.google_api_key)
    chroma.configure(settings)
    chroma.install_client_redirect(settings)
