"""
애플리케이션 설정

환경변수:
- APP_ENV: production | dev | test (기본 dev)
- INSIGHT_DB_PATH: SQLite 경로 (기본: production은 <repo>/insights.db, 그 외 data/test/insights.db)
- CHROMA_PATH: ChromaDB 경로 (기본: production은 <repo>/chroma_db, 그 외 data/test/chroma_db)
- INSIGHT_CONFIG_PATH: config.json 경로 (기본 <repo>/config.json)
- LLM_MODE: mock | live (기본: production은 live, 그 외 mock)
- ALLOWED_CHANNEL_IDS: 로그인을 허용할 YouTube 채널 ID 목록(쉼표 구분). **비어 있으면 모두 허용**(Google OAuth 동의 화면의
  테스트 사용자 제한에 맡김). 값을 지정하면 그 채널만 로그인 가능(기존 세션 포함).
- ADMIN_CHANNEL_IDS: 전역 설정(팩트시트 등)을 수정할 수 있는 관리자 채널 ID 목록. 운영에서 비어 있으면 관리자 없음(수정 불가).
  (config.json의 allowed_channel_ids / admin_channel_ids 배열로도 지정 가능, 환경변수가 우선)
- MAX_REEL_INPUT_TOKENS(기본 30000) / REEL_MAX_DURATION_S(기본 180): 인스타 릴스 분석 비용 가드
- INSTAGRAM_COOKIES_PATH(Netscape cookies.txt) / INSTAGRAM_COOKIES_BROWSER(로컬 개발용, 예: chrome)
- INSTAGRAM_COOLDOWN_S: yt-dlp 호출 사이 대기 초 범위 "5-10"(기본), 테스트·mock은 "0"
- CHROMA_HOST / CHROMA_PORT: Chroma 서버 모드 접속 정보 (미지정 시 로컬 PersistentClient)

안전 가드: production이 아닌 환경에서 운영 원본 경로(<repo>/insights.db, <repo>/chroma_db)를
가리키면 즉시 실패합니다.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, replace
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
    allowed_channel_ids: frozenset = field(default_factory=frozenset)
    admin_channel_ids: frozenset = field(default_factory=frozenset)
    # 인스타 릴스 분석 (비용 가드)
    max_reel_input_tokens: int = 30000
    reel_max_duration_s: int = 180
    instagram_cookies_path: str = ""
    instagram_cookies_browser: str = ""

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    def load_app_config(self) -> dict:
        """config.json (API 키, 프록시, 팩트시트) 로드. 없으면 빈 dict."""
        try:
            return json.loads(self.config_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def login_allowed(self, channel_id: str | None) -> bool:
        """목록이 비어 있으면 모두 허용(Google 동의 화면 제한에 위임), 지정하면 그 채널만"""
        if not self.allowed_channel_ids:
            return True
        return bool(channel_id) and channel_id in self.allowed_channel_ids

    def is_admin(self, channel_id: str | None) -> bool:
        if not self.admin_channel_ids:
            return not self.is_production
        return bool(channel_id) and channel_id in self.admin_channel_ids

    @property
    def access_configured(self) -> bool:
        """운영에서 관리자가 설정되었는지 (헬스체크·런북 점검용). 허용 목록은 선택 사항"""
        return bool(self.admin_channel_ids)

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


def _id_set(env, env_key: str, cfg: dict, cfg_key: str) -> frozenset:
    raw = env.get(env_key)
    items = raw.split(",") if raw is not None else (cfg.get(cfg_key) or [])
    return frozenset(i.strip() for i in items if isinstance(i, str) and i.strip())


def _int(env, key: str, default: int) -> int:
    try:
        v = int(str(env.get(key, "")).strip() or default)
    except ValueError:
        return default
    return v if v > 0 else default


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
        max_reel_input_tokens=_int(env, "MAX_REEL_INPUT_TOKENS", 30000),
        reel_max_duration_s=_int(env, "REEL_MAX_DURATION_S", 180),
        instagram_cookies_path=env.get("INSTAGRAM_COOKIES_PATH", "").strip(),
        instagram_cookies_browser=env.get("INSTAGRAM_COOKIES_BROWSER", "").strip(),
    )
    cfg = s.load_app_config()
    s = replace(s, allowed_channel_ids=_id_set(env, "ALLOWED_CHANNEL_IDS", cfg, "allowed_channel_ids"),
                admin_channel_ids=_id_set(env, "ADMIN_CHANNEL_IDS", cfg, "admin_channel_ids"))
    _guard(s)
    return s


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return build_settings()
