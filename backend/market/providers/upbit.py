"""업비트 공개 시세 (인증 불필요, IP당 초당 10건) — KRW 마켓 체결가"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Sequence

from backend.market import http, ratelimit
from backend.market.models import (AsOfBasis, FetchResult, InvalidValue, PriceType, ProductInfo, Quote, Session,
                                   SourceRef, parse_price)

NAME = "upbit"
ASSET_CLASSES = ("CRYPTO",)
PRICE_TYPES = (PriceType.TRADE,)
EDITIONS = None

BASE = "https://api.upbit.com"
HOSTS = frozenset({"api.upbit.com:443"})
CHUNK = 50   # URL 길이 여유


def is_configured() -> bool:
    return True


def _get(db: Path, path: str, params: dict | None = None):
    # Origin 헤더를 보내지 않는다(보내면 업비트가 더 엄격한 한도를 적용)
    return http.request_json("GET", BASE + path, db=db, hosts=HOSTS, bucket=ratelimit.UPBIT, params=params).data


def _quote(row: dict) -> Quote:
    ts = row.get("trade_timestamp")
    if isinstance(ts, bool) or not isinstance(ts, int) or ts <= 0:
        raise InvalidValue("trade_timestamp가 올바르지 않습니다")
    return Quote(price=parse_price(row.get("trade_price")), currency="KRW", price_type=PriceType.TRADE,
                 session=Session.CONTINUOUS, as_of=datetime.fromtimestamp(ts / 1000, tz=timezone.utc),
                 as_of_basis=AsOfBasis.SOURCE)


def _fetch_chunk(db: Path, ids: Sequence[str]) -> dict[str, dict]:
    data = _get(db, "/v1/ticker", {"markets": ",".join(ids)})
    if not isinstance(data, list):
        raise http.HttpError("업비트 응답 형식 오류")
    return {r.get("market"): r for r in data if isinstance(r, dict)}


def fetch(refs: Sequence[SourceRef], db: Path) -> list[FetchResult]:
    by_id: dict[str, list[SourceRef]] = {}
    for r in refs:
        by_id.setdefault(r.external_id, []).append(r)
    ids = list(by_id)
    rows: dict[str, dict] = {}
    errors: dict[str, str] = {}
    for i in range(0, len(ids), CHUNK):
        chunk = ids[i:i + CHUNK]
        try:
            rows.update(_fetch_chunk(db, chunk))
        except http.HttpError as e:
            if len(chunk) == 1 or e.status != 404:
                for m in chunk:
                    errors[m] = str(e)
                continue
            for m in chunk:   # 마켓 하나가 잘못되면 배치 전체가 404 → 개별로 격리
                try:
                    rows.update(_fetch_chunk(db, [m]))
                except http.HttpError as e2:
                    errors[m] = str(e2)
    out: list[FetchResult] = []
    for r in refs:
        row = rows.get(r.external_id)
        if row is None:
            out.append(FetchResult(r, error=errors.get(r.external_id, "응답에 마켓이 없습니다")))
            continue
        try:
            out.append(FetchResult(r, quotes=(_quote(row),)))
        except InvalidValue as e:
            out.append(FetchResult(r, error=f"검증 실패: {e}"))
    return out


def _markets(db: Path) -> list[dict]:
    data = _get(db, "/v1/market/all")
    return [m for m in data if isinstance(m, dict) and str(m.get("market", "")).startswith("KRW-")]


def validate(external_id: str, db: Path) -> ProductInfo:
    for m in _markets(db):
        if m["market"] == external_id:
            return ProductInfo(external_id, m.get("korean_name") or external_id, "KRW", "CRYPTO")
    raise InvalidValue(f"업비트 KRW 마켓이 아닙니다: {external_id}")


def search(q: str, db: Path) -> list[ProductInfo]:
    q = q.strip().lower()
    if not q:
        return []
    out = []
    for m in _markets(db):
        hay = f"{m['market']} {m.get('korean_name', '')} {m.get('english_name', '')}".lower()
        if q in hay:
            out.append(ProductInfo(m["market"], m.get("korean_name") or m["market"], "KRW", "CRYPTO"))
    return out[:30]
