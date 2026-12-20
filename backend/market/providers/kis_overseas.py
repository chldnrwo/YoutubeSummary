"""KIS 해외 주식·ETF 현재가 (Phase 1: 미국). 거래소(MIC) → KIS EXCD 표에 행을 추가하면 다른 시장도 붙는다.

- 장중: session=regular (observed). 폐장 후 60분 이내: 정규장 종가로 session=close.
  그 이후 응답은 애프터마켓 가격일 수 있어(실연동으로 확인 전) 저장하지 않고 직전 종가를 유지한다.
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

NAME = "kis_overseas"
ASSET_CLASSES = ("US_STOCK", "US_ETF")
PRICE_TYPES = (PriceType.TRADE,)
EDITIONS = None
EXCD = {"XNAS": "NAS", "XNYS": "NYS", "ARCX": "AMS"}   # ISO MIC → KIS 거래소 코드
CLOSE_WINDOW = timedelta(minutes=60)
SETTLE = timedelta(minutes=5)


def is_configured() -> bool:
    return kis.is_configured()


def _fetch_one(db: Path, cfg, r: SourceRef) -> dict:
    excd = EXCD.get(r.exchange or "")
    if excd is None:
        raise InvalidValue(f"지원하지 않는 거래소: {r.exchange}")
    return kis.get(db, cfg, kis.OVERSEAS_PRICE, "HHDFS00000300", {"AUTH": "", "EXCD": excd, "SYMB": r.external_id})


def fetch(refs: Sequence[SourceRef], db: Path) -> list[FetchResult]:
    cfg = kis_token.load_config()
    now = kis._now()
    out: list[FetchResult] = []
    for i, r in enumerate(refs):
        if i >= kis.RUN_CAP:
            out.append(FetchResult(r, skipped="run_cap"))
            continue
        mic = r.exchange or "XNYS"
        try:
            calendars.exchange(mic)
            state = calendars.market_state(mic, now)
            close_at = calendars.close_dt(mic, calendars.last_closed_session(mic, now))
            if state != "open" and not (close_at + SETTLE <= now < close_at + CLOSE_WINDOW):
                out.append(FetchResult(r, skipped="closed"))
                continue
            data = _fetch_one(db, cfg, r)
            out_ = data.get("output") or {}
            price = kis.num(out_.get("last"), "last")
            extra = {}
            if isinstance(out_.get("base"), str) and out_["base"].strip():
                extra["prev_close"] = out_["base"].strip()
            if state == "open":
                q = Quote(price, r.currency, PriceType.TRADE, Session.REGULAR, None, AsOfBasis.OBSERVED, extra=extra)
            else:
                q = Quote(price, r.currency, PriceType.TRADE, Session.CLOSE, close_at, AsOfBasis.SESSION_CLOSE, extra=extra)
            out.append(FetchResult(r, quotes=(q,)))
        except (http.HttpError, InvalidValue, ValueError) as e:
            out.append(FetchResult(r, error=mask(str(e))))
    return out


def validate(external_id: str, db: Path, exchange: str = "XNAS") -> ProductInfo:
    cfg = kis_token.load_config()
    if cfg is None:
        raise InvalidValue("KIS 인증정보가 설정되지 않았습니다")
    ref = SourceRef(0, 0, NAME, external_id, "US_STOCK", "USD", exchange, "US", external_id)
    kis.num((_fetch_one(db, cfg, ref).get("output") or {}).get("last"), "last")
    return ProductInfo(external_id, external_id, "USD", "US_STOCK", exchange, "US")


def search(q: str, db: Path) -> list[ProductInfo]:
    return []   # 해외 종목 마스터 검색은 Phase 2
