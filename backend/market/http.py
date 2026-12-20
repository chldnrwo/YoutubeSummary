"""
외부 시세 API 호출 공통 계층

- 호스트 허용 목록(`host:port`)과 https만 허용. URL에 사용자 정보가 있으면 거부.
- 리다이렉트는 따라가지 않는다(3xx는 오류). 프록시 env·.netrc 무시(trust_env=False). TLS 검증은 항상 켠다.
- 모든 요청(재시도 포함)은 전송 직전에 공유 리미터(ratelimit.acquire)를 거친다.
- 429 또는 공급원 고유 한도 신호(is_rate_limited)는 모든 프로세스에 벌칙(penalize)으로 전파한다.
- JSON은 float 대신 Decimal로 파싱한다. 오류 메시지에는 URL 쿼리·헤더를 넣지 않고 마스킹을 거친다.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlsplit

import requests

from backend.market import ratelimit
from backend.market.redact import get_logger, mask

log = get_logger("backend.market.http")

USER_AGENT = "insight-pipeline-market/1.0"
_local = threading.local()


class HttpError(Exception):
    def __init__(self, message: str, *, status: int | None = None, code: str | None = None,
                 retry_after: float | None = None):
        super().__init__(mask(message))
        self.status, self.code, self.retry_after = status, code, retry_after


class HostNotAllowed(HttpError):
    pass


class RateLimitedError(HttpError):
    pass


@dataclass(frozen=True)
class HttpResult:
    data: Any
    status: int
    headers: Mapping[str, str]


def _session() -> requests.Session:
    s = getattr(_local, "session", None)
    if s is None:
        s = requests.Session()
        s.trust_env = False          # 프록시 환경변수·.netrc 무시
        s.headers["User-Agent"] = USER_AGENT
        _local.session = s
    return s


def validate_target(method: str, url: str, hosts: frozenset[str],
                    check: Callable[[str, str], None] | None = None) -> str:
    """요청 직전 검증. 통과하면 경로를 반환한다."""
    p = urlsplit(url)
    if p.scheme != "https":
        raise HostNotAllowed(f"https만 허용합니다 ({p.scheme or '없음'})")
    if p.username or p.password:
        raise HostNotAllowed("URL에 사용자 정보를 넣을 수 없습니다")
    host = (p.hostname or "").lower()
    target = f"{host}:{p.port or 443}"
    if target not in hosts:
        raise HostNotAllowed(f"허용되지 않은 호스트: {target}")
    if check is not None:
        check(method.upper(), p.path)
    return p.path


def _json(text: str) -> Any:
    if not text:
        return None
    try:
        return json.loads(text, parse_float=Decimal)
    except ValueError:
        return None


def _retry_after(resp: Any) -> float | None:
    try:
        v = resp.headers.get("Retry-After")
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def request_json(method: str, url: str, *, db: Path, hosts: frozenset[str], bucket: ratelimit.Bucket | None = None,
                 also: Sequence[ratelimit.Bucket] = (), check: Callable[[str, str], None] | None = None,
                 params: Mapping[str, Any] | None = None, headers: Mapping[str, str] | None = None,
                 json_body: Any = None, timeout: float = 10.0, retries: int = 2,
                 is_rate_limited: Callable[[int, Any], bool] | None = None,
                 session: Any = None, clock: Callable[[], float] | None = None,
                 sleep: Callable[[float], None] | None = None) -> HttpResult:
    """허용 목록 검증 → (사용량 버킷) → 공유 리미터 → 전송. 재시도마다 다시 획득한다."""
    path = validate_target(method, url, hosts, check)
    host = urlsplit(url).hostname
    sess = session or _session()
    sleeper = sleep or ratelimit._sleep
    attempt = 0
    while True:
        for b in also:                       # 상한만 세는 버킷(예: 세트 읽기)은 대기하는 버킷보다 먼저
            ratelimit.acquire(db, b, clock=clock, sleep=sleep)
        if bucket is not None:
            ratelimit.acquire(db, bucket, clock=clock, sleep=sleep)   # 전송 직전에 획득
        err: HttpError
        try:
            resp = sess.request(method, url, params=params, headers=dict(headers or {}), json=json_body,
                                timeout=timeout, allow_redirects=False, verify=True)
        except (requests.Timeout, requests.ConnectionError) as e:
            err = HttpError(f"{method} {host}{path}: {type(e).__name__}")
        else:
            status = resp.status_code
            if 300 <= status < 400:
                raise HttpError(f"{method} {host}{path}: 리다이렉트({status})는 따라가지 않습니다", status=status)
            data = _json(resp.text)
            code = str(data.get("msg_cd")) if isinstance(data, dict) and data.get("msg_cd") else None
            limited = status == 429 or (is_rate_limited is not None and is_rate_limited(status, data))
            if limited:
                ra = _retry_after(resp)
                if bucket is not None:
                    ratelimit.penalize(db, bucket.name, ra if ra is not None else 1.0, clock=clock)
                err = RateLimitedError(f"{method} {host}{path}: 호출 한도 초과(HTTP {status})", status=status,
                                       code=code, retry_after=ra)
            elif status >= 500:
                err = HttpError(f"{method} {host}{path}: HTTP {status}", status=status, code=code)
            elif status >= 400:
                raise HttpError(f"{method} {host}{path}: HTTP {status}" + (f" {code}" if code else ""),
                                status=status, code=code)
            else:
                if data is None and resp.text:
                    raise HttpError(f"{method} {host}{path}: JSON이 아닌 응답", status=status)
                return HttpResult(data, status, dict(resp.headers))
        if attempt >= retries:
            raise err
        attempt += 1
        log.warning("재시도 %d/%d: %s", attempt, retries, err)
        if not isinstance(err, RateLimitedError):
            sleeper(0.5 * 2 ** (attempt - 1))
