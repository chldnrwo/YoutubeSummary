"""수동 입력 공급원 — 자동 수집이 없는 상품(한국판 박스 등)의 시세를 사람이 기록한다

- 수동도 공급원이다. 가격 유형(trade/ask/bid/estimate)을 반드시 지정해 실거래가와 호가를 구분한다.
- 기준시각(as_of)은 입력자가 말한 시각이며 미래일 수 없다. 기존 값보다 과거 시각은 409(StaleManualQuote),
  같은 시각은 정정으로 허용한다.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Sequence

from backend.market import store
from backend.market.models import (AsOfBasis, FetchResult, InvalidValue, PriceType, ProductInfo, Quote, Session,
                                   SourceRef, from_iso, parse_price, utcnow)

NAME = "manual"
ASSET_CLASSES = ("CARD_BOX", "CARD_PACK", "CARD_DECK", "CARD", "OTHER")
PRICE_TYPES = (PriceType.TRADE, PriceType.ASK, PriceType.BID, PriceType.ESTIMATE)
EDITIONS = None
FUTURE_TOLERANCE = timedelta(minutes=5)


class StaleManualQuote(Exception):
    """더 최근 시각의 수동 시세가 이미 있다 (HTTP 409)"""


def is_configured() -> bool:
    return True


def fetch(refs: Sequence[SourceRef], db: Path) -> list[FetchResult]:
    return [FetchResult(r, skipped="manual_only") for r in refs]      # 자동 수집 대상이 아님


def validate(external_id: str, db: Path) -> ProductInfo:
    return ProductInfo(external_id, external_id, "KRW", "OTHER")


def search(q: str, db: Path) -> list[ProductInfo]:
    return []


def record(db: Path, source_id: int, *, price, price_type: str, as_of: datetime, note: str | None = None,
           now: datetime | None = None) -> Quote:
    ref = store.get_source(db, source_id)
    if ref is None or ref.provider != NAME:
        raise InvalidValue("수동 입력 source가 아닙니다")
    try:
        ptype = PriceType(price_type)
    except ValueError:
        raise InvalidValue("price_type이 올바르지 않습니다") from None
    if ptype not in PRICE_TYPES:
        raise InvalidValue("수동 입력은 trade·ask·bid·estimate만 허용합니다")
    now = now or utcnow()
    if as_of.tzinfo is None:
        raise InvalidValue("as_of는 시간대가 있는 시각이어야 합니다")
    if as_of > now + FUTURE_TOLERANCE:
        raise InvalidValue("as_of가 미래입니다")
    for row in store.latest_quotes(db, [source_id]):
        if row["price_type"] == str(ptype) and row["as_of"] and from_iso(row["as_of"]) > as_of:
            raise StaleManualQuote("더 최근 시각의 수동 시세가 이미 있습니다")
    q = Quote(parse_price(price), ref.currency, ptype, Session.NONE, as_of, AsOfBasis.SOURCE,
              extra={"note": note[:200]} if note else {})
    store.record_result(db, FetchResult(ref, quotes=(q,)), fetched_at=now)
    return q
