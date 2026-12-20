"""KIS 접근 토큰 파일 캐시

- 토큰은 DB가 아니라 `MARKET_STATE_DIR/kis_token.json`에 둔다(DB 사본·백업으로 퍼지는 것을 방지). 암호화는 하지 않는다
  (키가 같은 서버 env에 있어 실익이 없음) — 대신 파일 권한(0600/0700)과 gitignore로 보호한다.
- 토큰 발급은 FileLock 안에서만 한다: 다시 읽어 유효하면 재사용, 마지막 발급 시도 65초 이내면 대기, 발급 시도 시각을 먼저 기록.
- 만료 응답을 받았을 때 호출자는 invalid_token을 넘겨 재발급을 1회만 요청한다(다른 프로세스가 이미 갱신했으면 그 토큰을 쓴다).
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from filelock import FileLock

from backend.market import http
from backend.market.ratelimit import KIS_TOKEN
from backend.market.redact import get_logger, register_secret

log = get_logger("backend.market.kis_token")

REAL_HOST, MOCK_HOST = "openapi.koreainvestment.com:9443", "openapivts.koreainvestment.com:29443"
RENEW_MARGIN = 30 * 60          # 만료 30분 전부터 재발급 대상
ISSUE_INTERVAL = 65.0           # KIS: 토큰 발급은 1분에 1회


class KisConfigError(Exception):
    pass


@dataclass(frozen=True)
class KisConfig:
    env: str               # real | mock
    appkey: str
    appsecret: str

    @property
    def base_url(self) -> str:
        return "https://" + (REAL_HOST if self.env == "real" else MOCK_HOST)

    @property
    def hosts(self) -> frozenset[str]:
        return frozenset({REAL_HOST if self.env == "real" else MOCK_HOST})

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.appkey.encode()).hexdigest()[:16]


def load_config() -> KisConfig | None:
    """env에서 읽는다. 키가 없으면 None(미설정). 값은 어디에도 기록하지 않는다."""
    key, secret = os.environ.get("KIS_APP_KEY", ""), os.environ.get("KIS_APP_SECRET", "")
    if not key or not secret:
        return None
    env = os.environ.get("KIS_ENV", "real").strip().lower()
    if env not in ("real", "mock"):
        raise KisConfigError("KIS_ENV는 real 또는 mock이어야 합니다")
    return KisConfig(env, key, secret)


def state_dir() -> Path:
    d = os.environ.get("MARKET_STATE_DIR")
    p = Path(d) if d else Path(__file__).resolve().parents[2] / "data" / "market_state"
    p.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(p, 0o700)
    return p


def _read(path: Path) -> dict | None:
    try:
        if os.name == "posix" and stat.S_IMODE(path.stat().st_mode) & 0o077:
            log.warning("토큰 파일 권한이 넓어 사용하지 않습니다")
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    if os.name == "posix":
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _usable(st: dict | None, cfg: KisConfig, now: float) -> bool:
    return bool(st and st.get("env") == cfg.env and st.get("appkey_fp") == cfg.fingerprint
                and st.get("access_token") and st.get("expires_at", 0) - now >= RENEW_MARGIN)


def ensure_token(db: Path, cfg: KisConfig, *, invalid_token: str | None = None, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, directory: Path | None = None) -> str:
    d = directory or state_dir()
    path = d / "kis_token.json"
    with FileLock(str(d / "kis_token.lock"), timeout=180):
        st = _read(path)
        now = clock()
        if st and invalid_token and st.get("access_token") == invalid_token:
            st = None                                    # 서버가 거부한 토큰은 폐기
        if _usable(st, cfg, now):
            register_secret(st["access_token"])
            return st["access_token"]
        last = (st or _read(path) or {}).get("last_issue_attempt_at", 0)
        wait = ISSUE_INTERVAL - (now - last)
        if wait > 0:
            sleep(wait)
            now = clock()
        _write(path, {**(st or {}), "env": cfg.env, "appkey_fp": cfg.fingerprint,
                      "last_issue_attempt_at": now})                            # 발급 시도 시각을 먼저 기록(기존 토큰은 유지)
        res = http.request_json(
            "POST", cfg.base_url + "/oauth2/tokenP", db=db, hosts=cfg.hosts, bucket=KIS_TOKEN,
            check=lambda m, p: None if (m, p) == ("POST", "/oauth2/tokenP") else _deny(m, p),
            json_body={"grant_type": "client_credentials", "appkey": cfg.appkey, "appsecret": cfg.appsecret},
            retries=0, clock=None, sleep=None).data
        token = res.get("access_token") if isinstance(res, dict) else None
        if not token:
            raise http.HttpError("KIS 토큰 응답에 access_token이 없습니다")
        register_secret(token)
        expires_in = res.get("expires_in")
        ttl = float(expires_in) if isinstance(expires_in, (int, float)) and not isinstance(expires_in, bool) else 86400.0
        issued = clock()
        _write(path, {"env": cfg.env, "appkey_fp": cfg.fingerprint, "access_token": token, "issued_at": issued,
                      "expires_at": issued + ttl, "last_issue_attempt_at": now})
        return token


def _deny(method: str, path: str) -> None:
    raise http.HostNotAllowed(f"허용되지 않은 요청: {method} {path}")


def token_status(directory: Path | None = None) -> dict:
    """만료 시각만 반환 (토큰 값은 절대 반환하지 않음)"""
    st = _read((directory or state_dir()) / "kis_token.json")
    if not st or not st.get("access_token"):
        return {"issued": False}
    return {"issued": True, "env": st.get("env"), "expires_at": st.get("expires_at")}
