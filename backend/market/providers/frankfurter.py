"""Frankfurter(ECB 기준환율) — price_type=reference. 실제 환전 체결가가 아니다."""
from __future__ import annotations

from datetime import date, datetime, time
from pathlib import Path
from typing import Sequence

from backend.market import http, ratelimit
from backend.market.calendars import BERLIN
from backend.market.models import (AsOfBasis, FetchResult, InvalidValue, PriceType, ProductInfo, Quote, Session,
                                   SourceRef, parse_rate)

NAME = "frankfurter"
ASSET_CLASSES = ("FX",)
PRICE_TYPES = (PriceType.REFERENCE,)
EDITIONS = None

BASE = "https://api.frankfurter.dev"
HOSTS = frozenset({"api.frankfurter.dev:443"})


def is_configured() -> bool:
    return True


def _pair(external_id: str) -> tuple[str, str]:
    base, _, quote = external_id.partition("/")
    if len(base) != 3 or len(quote) != 3 or not (base + quote).isalpha() or not (base + quote).isupper() or base == quote:
        raise InvalidValue(f"통화쌍 형식이 올바르지 않습니다(예: USD/KRW): {external_id}")
    return base, quote


def fetch(refs: Sequence[SourceRef], db: Path) -> list[FetchResult]:
    groups: dict[str, set[str]] = {}
    bad: dict[int, str] = {}
    for r in refs:
        try:
            b, q = _pair(r.external_id)
            groups.setdefault(b, set()).add(q)
        except InvalidValue as e:
            bad[r.source_id] = str(e)
    got: dict[str, tuple[date, dict]] = {}
    errs: dict[str, str] = {}
    for base, quotes in groups.items():   # 기준 통화별 1회 호출
        try:
            res = http.request_json("GET", BASE + "/v1/latest", db=db, hosts=HOSTS, bucket=ratelimit.FRANKFURTER,
                                    params={"base": base, "symbols": ",".join(sorted(quotes))}).data
            got[base] = (date.fromisoformat(res["date"]), res["rates"])
        except (http.HttpError, KeyError, ValueError, TypeError) as e:
            errs[base] = str(e) or type(e).__name__
    out: list[FetchResult] = []
    for r in refs:
        if r.source_id in bad:
            out.append(FetchResult(r, error=bad[r.source_id]))
            continue
        base, quote = _pair(r.external_id)
        if base not in got:
            out.append(FetchResult(r, error=errs.get(base, "응답 없음")))
            continue
        d, rates = got[base]
        try:
            rate = parse_rate(rates.get(quote))
            as_of = datetime.combine(d, time(16, 0), tzinfo=BERLIN)   # ECB 기준환율 공표 시각(근사) — 기준일 의미
            out.append(FetchResult(r, quotes=(Quote(rate, quote, PriceType.REFERENCE, Session.NONE, as_of,
                                                    AsOfBasis.SESSION_CLOSE),)))
        except InvalidValue as e:
            out.append(FetchResult(r, error=f"검증 실패: {e}"))
    return out


def validate(external_id: str, db: Path) -> ProductInfo:
    base, quote = _pair(external_id)
    return ProductInfo(external_id, f"{base}/{quote}", quote, "FX")


def search(q: str, db: Path) -> list[ProductInfo]:
    return []
