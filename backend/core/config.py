"""
애플리케이션 설정

환경변수:
- APP_ENV: production | dev | test (기본 dev)
- INSIGHT_DB_PATH: SQLite 경로 (기본: production은 <repo>/insights.db, 그 외 data/test/insights.db)
- CHROMA_PATH: ChromaDB 경로 (기본: production은 <repo>/chroma_db, 그 외 data/test/chroma_db)
- INSIGHT_CONFIG_PATH: config.json 경로 (기본 <repo>/config.json)
- LLM_MODE: mock | live (기본: production은 live, 그 외 mock)
- CHROMA_HOST / CHROMA_PORT: Chroma 서버 모드 접속 정보 (미지정 시 로컬 PersistentClient)

안전 가드: production이 아닌 환경에서 운영 원본 경로(<repo>/insights.db, <repo>/chroma_db)를
가리키면 즉시 실패합니다.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PROD_DB_PATH = REPO_ROOT / "insights.db"
PROD_CHROMA_PATH = REPO_ROOT / "chroma_db"


class UnsafePathError(RuntimeError):
    """비운영 환경에서 운영 원본 데이터 경로를 사용하려 할 때 발생"""


@dataclass(frozen=True)
class Settings:
    app_env: str
    db_path: Path
    chroma_path: Path
    config_path: Path
    llm_mode: str
    chroma_host: str | None = None
    chroma_port: int = 8001
    public_origin: str = "http://localhost:5173"
    allowed_origins: tuple[str, ...] = field(default_factory=tuple)
    cookie_secure: bool = False
    dev_login: bool = False   # 개발·E2E용 로그인 우회 (production에서는 강제로 False)

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    def load_app_config(self) -> dict:
        """config.json (API 키, 프록시, 팩트시트) 로드. 없으면 빈 dict."""
        try:
            return json.loads(self.config_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    @property
    def google_api_key(self) -> str:
        return os.environ.get("GOOGLE_API_KEY") or self.load_app_config().get("GOOGLE_API_KEY", "")

    @property
    def qwen_api_key(self) -> str:
        return os.environ.get("QWEN_API_KEY") or self.load_app_config().get("QWEN_API_KEY", "")


def _guard(settings: Settings) -> None:
    if settings.is_production:
        return
    if settings.db_path.resolve() == PROD_DB_PATH.resolve():
        raise UnsafePathError(f"[GUARD] APP_ENV={settings.app_env}에서 운영 DB 원본({PROD_DB_PATH})을 사용할 수 없습니다.")
    if settings.chroma_path.resolve() == PROD_CHROMA_PATH.resolve():
        raise UnsafePathError(f"[GUARD] APP_ENV={settings.app_env}에서 운영 Chroma 원본({PROD_CHROMA_PATH})을 사용할 수 없습니다.")


def build_settings(env: dict | None = None) -> Settings:
    env = os.environ if env is None else env
    app_env = env.get("APP_ENV", "dev")
    prod = app_env == "production"
    default_db = PROD_DB_PATH if prod else REPO_ROOT / "data" / "test" / "insights.db"
    default_chroma = PROD_CHROMA_PATH if prod else REPO_ROOT / "data" / "test" / "chroma_db"
    public_origin = env.get("PUBLIC_ORIGIN", "http://localhost:5173")
    origins = tuple(o.strip() for o in env.get("ALLOWED_ORIGINS", public_origin).split(",") if o.strip())
    s = Settings(
        app_env=app_env,
        db_path=Path(env.get("INSIGHT_DB_PATH", default_db)),
        chroma_path=Path(env.get("CHROMA_PATH", default_chroma)),
        config_path=Path(env.get("INSIGHT_CONFIG_PATH", REPO_ROOT / "config.json")),
        llm_mode=env.get("LLM_MODE", "live" if prod else "mock"),
        chroma_host=env.get("CHROMA_HOST") or None,
        chroma_port=int(env.get("CHROMA_PORT", "8001")),
        public_origin=public_origin,
        allowed_origins=origins,
        cookie_secure=env.get("COOKIE_SECURE", "1" if prod else "0") == "1",
        dev_login=(not prod) and env.get("DEV_LOGIN") == "1",
    )
    _guard(s)
    return s


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return build_settings()
