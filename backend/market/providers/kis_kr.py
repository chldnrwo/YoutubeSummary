"""KIS 국내 주식·ETF 현재가 (KRX 정규시장 J만 조회)

- 장중: session=regular, 기준시각 미상(observed). 응답에 체결 시각이 없어 수집 시각을 체결 시각처럼 쓰지 않는다.
- 장 마감 후·휴장일: 직전 정규장 종가를 session=close(세션 마감 시각 추정)로 기록한다.
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Sequence

from backend.market import calendars, http, kis_token
from backend.market.models import (AsOfBasis, FetchResult, InvalidValue, PriceType, ProductInfo, Quote, Session,
                                   SourceRef)
from backend.market.providers import kis
from backend.market.redact import mask

NAME = "kis_kr"
ASSET_CLASSES = ("KR_STOCK", "KR_ETF")
PRICE_TYPES = (PriceType.TRADE,)
EDITIONS = None
MIC = "XKRX"
SETTLE = timedelta(minutes=5)   # 마감 직후 5분은 종가 확정 전으로 보고 close로 쓰지 않는다


def is_configured() -> bool:
    return kis.is_configured()


def fetch(refs: Sequence[SourceRef], db: Path) -> list[FetchResult]:
    cfg = kis_token.load_config()
    now = kis._now()
    state = calendars.market_state(MIC, now)
    last = calendars.last_closed_session(MIC, now)
    close_at = calendars.close_dt(MIC, last)
    if state != "open" and now < close_at + SETTLE:
        return [FetchResult(r, skipped="settling") for r in refs]
    out: list[FetchResult] = []
    for i, r in enumerate(refs):
        if i >= kis.RUN_CAP:
            out.append(FetchResult(r, skipped="run_cap"))
            continue
        try:
            data = kis.get(db, cfg, kis.DOMESTIC_PRICE, "FHKST01010100",
                           {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": r.external_id})
            price = kis.num((data.get("output") or {}).get("stck_prpr"), "stck_prpr")
            if state == "open":
                q = Quote(price, r.currency, PriceType.TRADE, Session.REGULAR, None, AsOfBasis.OBSERVED)
            else:
                q = Quote(price, r.currency, PriceType.TRADE, Session.CLOSE, close_at, AsOfBasis.SESSION_CLOSE)
            out.append(FetchResult(r, quotes=(q,)))
        except (http.HttpError, InvalidValue) as e:
            out.append(FetchResult(r, error=mask(str(e))))
    return out


def validate(external_id: str, db: Path) -> ProductInfo:
    cfg = kis_token.load_config()
    if cfg is None:
        raise InvalidValue("KIS 인증정보가 설정되지 않았습니다")
    data = kis.get(db, cfg, kis.DOMESTIC_PRICE, "FHKST01010100",
                   {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": external_id})
    kis.num((data.get("output") or {}).get("stck_prpr"), "stck_prpr")
    return ProductInfo(external_id, external_id, "KRW", "KR_STOCK", MIC, "KR")


def search(q: str, db: Path) -> list[ProductInfo]:
    return []   # 국내 종목 검색은 기존 market_fetch_core.search_stocks를 API 계층에서 사용
