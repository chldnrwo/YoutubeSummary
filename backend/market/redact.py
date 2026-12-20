"""
인증정보 마스킹

- 환경변수의 API 키·시크릿 값, 실행 중 발급된 토큰(register_secret), Bearer/헤더 패턴을 `***`로 바꿉니다.
- 로그·예외 메시지·API 응답에 인증정보가 남지 않게 하는 마지막 방어선입니다 (1차 방어는 애초에 넣지 않는 것).
"""
from __future__ import annotations

import logging
import os
import re
import threading

SECRET_ENV = ("KIS_APP_KEY", "KIS_APP_SECRET", "CARDMOCHI_API_KEY")
MIN_SECRET_LEN = 6

_runtime: set[str] = set()
_lock = threading.Lock()

_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=\-]+")
_KV = re.compile(r"""(?i)\b(appkey|appsecret|authorization|access_token|api[-_]?key)(["']?\s*[:=]\s*["']?)([^\s,"'}&]+)""")


def register_secret(value: str | None) -> None:
    """실행 중 알게 된 비밀값(예: 발급받은 접근 토큰)을 마스킹 대상에 추가"""
    if value and len(value) >= MIN_SECRET_LEN:
        with _lock:
            _runtime.add(value)


def _secret_values() -> list[str]:
    vals = {os.environ.get(k, "") for k in SECRET_ENV}
    with _lock:
        vals |= _runtime
    # 긴 값부터 치환해야 부분 문자열 충돌이 없음
    return sorted((v for v in vals if len(v) >= MIN_SECRET_LEN), key=len, reverse=True)


def mask(text: object) -> str:
    s = str(text)
    for v in _secret_values():
        s = s.replace(v, "***")
    s = _BEARER.sub("Bearer ***", s)
    return _KV.sub(lambda m: f"{m.group(1)}{m.group(2)}***", s)


class SecretFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = mask(record.getMessage())
            record.args = ()
        except Exception:  # 로깅 때문에 수집이 죽지 않게
            pass
        return True


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    if not any(isinstance(f, SecretFilter) for f in logger.filters):
        logger.addFilter(SecretFilter())
    return logger
