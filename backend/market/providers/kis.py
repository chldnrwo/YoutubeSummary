"""KIS Open API 시세 조회 클라이언트 (국내·해외 공용)

보안 경계(주문 API 금지):
- 호스트·(method, path, tr_id) 허용 목록만 호출한다. `/trading/` 등 그 밖의 경로와 tr_id는 요청 전에 거부한다.
- 리다이렉트 금지, 프록시 env 무시, TLS 검증은 http.request_json이 보장한다.
- KIS 앱키는 조회 전용 권한이 아니다. 이 허용 목록은 코드의 실수를 막을 뿐 키 유출을 막지 못한다.
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from backend.market import http, kis_token
from backend.market.models import InvalidValue, utcnow
from backend.market.ratelimit import KIS_REST_MOCK, KIS_REST_REAL

DOMESTIC_PRICE = "/uapi/domestic-stock/v1/quotations/inquire-price"
OVERSEAS_PRICE = "/uapi/overseas-price/v1/quotations/price"

# (method, path) → tr_id. 이 표에 없는 요청은 보내지 않는다.
ALLOWED: dict[tuple[str, str], str] = {
    ("GET", DOMESTIC_PRICE): "FHKST01010100",
    ("GET", OVERSEAS_PRICE): "HHDFS00000300",
}
TOKEN_EXPIRED_CODES = {"EGW00123", "EGW00121"}   # 기간 만료 / 유효하지 않은 토큰
RATE_LIMIT_CODE = "EGW00201"                      # 초당 거래건수 초과
RUN_CAP = 200                                     # 1회 실행당 요청 상한

_now: Callable[[], datetime] = utcnow


def is_configured() -> bool:
    try:
        return kis_token.load_config() is not None
    except kis_token.KisConfigError:
        return False


def _check(method: str, path: str) -> None:
    if (method, path) not in ALLOWED:
        raise http.HostNotAllowed(f"허용되지 않은 KIS 요청: {method} {path}")


def get(db: Path, cfg: kis_token.KisConfig, path: str, tr_id: str, params: dict[str, str]) -> dict:
    """허용 목록 검증 → 토큰 → 공유 리미터 → 전송. 토큰 만료 응답은 같은 호출 안에서 1회만 재발급한다."""
    if ALLOWED.get(("GET", path)) != tr_id:
        raise http.HostNotAllowed(f"허용되지 않은 KIS tr_id: {path}")
    bucket = KIS_REST_REAL if cfg.env == "real" else KIS_REST_MOCK
    token = kis_token.ensure_token(db, cfg)
    for attempt in (0, 1):
        try:
            res = http.request_json(
                "GET", cfg.base_url + path, db=db, hosts=cfg.hosts, bucket=bucket, check=_check, params=params,
                headers={"authorization": f"Bearer {token}", "appkey": cfg.appkey, "appsecret": cfg.appsecret,
                         "tr_id": tr_id, "custtype": "P", "content-type": "application/json; charset=utf-8"},
                is_rate_limited=lambda s, d: isinstance(d, dict) and d.get("msg_cd") == RATE_LIMIT_CODE)
        except http.HttpError as e:
            if e.code in TOKEN_EXPIRED_CODES and attempt == 0:      # 만료는 HTTP 4xx/5xx로도 온다 — 재발급은 1회만
                token = kis_token.ensure_token(db, cfg, invalid_token=token)
                continue
            raise
        data = res.data if isinstance(res.data, dict) else {}
        if data.get("rt_cd") == "0":
            return data
        if data.get("msg_cd") in TOKEN_EXPIRED_CODES and attempt == 0:
            token = kis_token.ensure_token(db, cfg, invalid_token=token)
            continue
        raise http.HttpError(f"KIS 응답 오류 {data.get('msg_cd')}: {data.get('msg1', '')}", code=data.get("msg_cd"))
    raise http.HttpError("KIS 토큰 재발급 후에도 실패")


def num(value: Any, name: str) -> Decimal:
    from backend.market.models import parse_price
    if not isinstance(value, str):
        raise InvalidValue(f"{name}: 문자열이 아닙니다")
    return parse_price(value.strip())
