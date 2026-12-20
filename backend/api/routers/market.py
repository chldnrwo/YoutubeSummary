"""시세 수집 엔진 관리 API (관리자 전용, 시세는 공유 데이터). 주문 관련 API는 없다."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from backend.api.deps import admin_user, get_app_settings, not_found
from backend.core.config import Settings
from backend.core.db import get_conn
from backend.market import calendars, kis_token, ratelimit, runner, store, valuation
from backend.market.models import InvalidValue, PriceType, SourceRef, from_iso, utcnow
from backend.market.providers import PROVIDERS, manual

router = APIRouter(prefix="/api/market", tags=["market"], dependencies=[Depends(admin_user)])

_USER_ERRORS = (InvalidValue, ValueError, KeyError)


def _provider(name: str):
    mod = PROVIDERS.get(name)
    if mod is None:
        raise HTTPException(422, f"알 수 없는 공급원입니다: {name}")
    return mod


# ---------------------------------------------------------------- 조회
def _quote_view(ref: SourceRef, q: dict, now: datetime) -> dict:
    as_of, fetched = store.parse_row_times(q)
    f = calendars.freshness(provider=ref.provider, exchange_mic=ref.exchange, session=q["session"], as_of=as_of,
                            as_of_basis=q["as_of_basis"], fetched_at=fetched, now=now, meta=ref.meta)
    return {**{k: q[k] for k in ("price_type", "session", "price", "currency", "as_of", "as_of_basis", "fetched_at",
                                 "sample_count", "low", "high")},
            "estimated_time": q["as_of_basis"] == "observed",    # 화면에서 '추정' 배지
            "stale": f.stale, "stale_reason": f.reason}


def _source_view(ref: SourceRef, quotes: list[dict], health: dict | None, now: datetime) -> dict:
    h = health or {}
    last_ok = from_iso(h["last_success_at"]) if h.get("last_success_at") else None
    created = _naive_utc(ref.created_at)      # CURRENT_TIMESTAMP 형식 (UTC)
    return {"id": ref.source_id, "provider": ref.provider, "external_id": ref.external_id,
            "known_provider": ref.provider in PROVIDERS, "meta": ref.meta,
            "quotes": [_quote_view(ref, q, now) for q in quotes],
            "health": {"last_attempt_at": h.get("last_attempt_at"), "last_success_at": h.get("last_success_at"),
                       "last_error": h.get("last_error"), "fail_streak": h.get("fail_streak", 0),
                       "collect_failing": calendars.collect_failing(
                           ref.provider, last_success_at=last_ok, created_at=created,
                           fail_streak=h.get("fail_streak", 0), now=now)}}


def _naive_utc(s: str | None) -> datetime | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "")).replace(tzinfo=timezone.utc)


@router.get("/instruments")
def list_instruments(settings: Settings = Depends(get_app_settings)):
    db, now = settings.db_path, utcnow()
    conn = get_conn(db)
    insts = [dict(r) for r in conn.execute("SELECT * FROM market_instruments ORDER BY active DESC, asset_class, name")]
    refs = store.load_sources(db, active_only=False)
    health = store.health_rows(db)
    by_src: dict[int, list[dict]] = {}
    for q in store.latest_quotes(db):
        by_src.setdefault(q["source_id"], []).append(q)
    items = []
    for i in insts:
        srcs = [_source_view(r, by_src.get(r.source_id, []), health.get(r.source_id), now)
                for r in refs if r.instrument_id == i["id"]]
        meta = json.loads(i["meta_json"])
        items.append({"id": i["id"], "asset_class": i["asset_class"], "name": i["name"], "exchange": i["exchange"],
                      "country": i["country"], "currency": i["currency"], "active": bool(i["active"]), "meta": meta,
                      "valuation": valuation.pick(db, i["id"], now), "sources": srcs})
    return {"items": items, "attribution": "Prices from CardMochi"}


@router.get("/instruments/{instrument_id}/history")
def instrument_history(instrument_id: int, days: int = Query(90, ge=1, le=3650),
                       settings: Settings = Depends(get_app_settings)):
    db = settings.db_path
    refs = [r for r in store.load_sources(db, active_only=False) if r.instrument_id == instrument_id]
    if not refs:
        raise not_found("상품")
    rows = []
    for r in refs:
        for ptype in PriceType:
            rows += [{**h, "provider": r.provider, "external_id": r.external_id}
                     for h in store.history(db, r.source_id, ptype.value, days)]
    rows.sort(key=lambda h: h["date"])
    return {"items": rows}


@router.get("/search")
async def search(provider: str, q: str = Query(min_length=1, max_length=60),
                 settings: Settings = Depends(get_app_settings)):
    mod = _provider(provider)
    if provider == "kis_kr":      # 국내 종목 검색은 기존 KRX 목록(프로세스 캐시)을 재사용한다
        from backend.services.market_fetch_core import search_stocks

        rows = await run_in_threadpool(search_stocks, q.strip(), 20)
        return {"items": [{"external_id": r["symbol"], "name": r["name"], "currency": "KRW", "asset_class": "KR_STOCK",
                           "exchange": "XKRX", "country": "KR"} for r in rows]}
    try:
        found = await run_in_threadpool(mod.search, q, settings.db_path)
    except _USER_ERRORS as e:
        raise HTTPException(422, str(e)) from e
    except Exception as e:
        raise HTTPException(502, f"검색 실패: {type(e).__name__}") from e
    return {"items": [{"external_id": p.external_id, "name": p.name, "currency": p.currency, "asset_class": p.asset_class,
                       "exchange": p.exchange, "country": p.country} for p in found]}


@router.get("/fx")
def fx(date: str = Query(pattern=r"^\d{4}-\d{2}-\d{2}$"), settings: Settings = Depends(get_app_settings)):
    """날짜 D 이전(포함) 가장 최근 기준환율 — 사용한 기준일을 함께 반환"""
    out = []
    for r in store.load_sources(settings.db_path, "frankfurter", active_only=False):
        row = store.fx_rate_on(settings.db_path, r.source_id, date)
        out.append({"pair": r.external_id, "rate": row["price"] if row else None, "rate_date": row["date"] if row else None})
    return {"date": date, "items": out}


@router.get("/status")
def status(settings: Settings = Depends(get_app_settings)):
    db, now = settings.db_path, utcnow()
    refs = store.load_sources(db, active_only=False)
    active = store.load_sources(db)
    health = store.health_rows(db)
    providers = []
    for name, mod in PROVIDERS.items():
        mine = [r for r in active if r.provider == name]
        failing = sum(1 for r in mine if _source_view(r, [], health.get(r.source_id), now)["health"]["collect_failing"])
        providers.append({"name": name, "configured": bool(mod.is_configured()), "sources": len(mine),
                          "collect_failing": failing})
    unknown = sorted({r.provider for r in refs if r.provider not in PROVIDERS})
    buckets = [ratelimit.UPBIT, ratelimit.FRANKFURTER, ratelimit.CARDMOCHI, ratelimit.CARDMOCHI_SET,
               ratelimit.KIS_REST_REAL, ratelimit.KIS_TOKEN]
    usage = [{"bucket": b.name, "period": b.period, "cap": b.cap,
              "used": ratelimit.usage(db, b.name, ratelimit.period_key(now.timestamp(), b.period))} for b in buckets]
    return {"providers": providers, "unknown_providers": unknown, "usage": usage,
            "kis_token": kis_token.token_status(),            # 만료 시각만 (토큰 값은 반환하지 않음)
            "calendar_warnings": calendars.calendar_warnings(now)}


# ---------------------------------------------------------------- 변경
class InstrumentIn(BaseModel):
    asset_class: str = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=200)
    currency: str = Field(min_length=3, max_length=3)
    exchange: str | None = None
    country: str | None = None
    meta: dict[str, Any] = Field(default_factory=dict)


@router.post("/instruments")
def create_instrument(body: InstrumentIn, settings: Settings = Depends(get_app_settings)):
    try:
        iid = store.create_instrument(settings.db_path, asset_class=body.asset_class, name=body.name,
                                      currency=body.currency, exchange=body.exchange, country=body.country,
                                      meta=body.meta)
    except _USER_ERRORS as e:
        raise HTTPException(422, str(e)) from e
    return {"id": iid}


class ActiveIn(BaseModel):
    active: bool


@router.patch("/instruments/{instrument_id}")
def patch_instrument(instrument_id: int, body: ActiveIn, settings: Settings = Depends(get_app_settings)):
    if not store.set_instrument_active(settings.db_path, instrument_id, body.active):
        raise not_found("상품")
    return {"ok": True}


class SourceIn(BaseModel):
    provider: str = Field(min_length=1, max_length=32)
    external_id: str = Field(min_length=1, max_length=200)
    meta: dict[str, Any] = Field(default_factory=dict)


@router.post("/instruments/{instrument_id}/sources")
async def add_source(instrument_id: int, body: SourceIn, settings: Settings = Depends(get_app_settings)):
    mod = _provider(body.provider)
    db = settings.db_path
    if get_conn(db).execute("SELECT 1 FROM market_instruments WHERE id = ?", (instrument_id,)).fetchone() is None:
        raise not_found("상품")
    validate = getattr(mod, "validate", None)
    if validate is not None and mod.is_configured():
        try:
            await run_in_threadpool(validate, body.external_id, db)
        except _USER_ERRORS as e:
            raise HTTPException(422, str(e)) from e
        except Exception as e:
            raise HTTPException(502, f"공급원 확인 실패: {type(e).__name__}") from e
    try:
        sid = await run_in_threadpool(store.add_source, db, instrument_id, body.provider, body.external_id, body.meta)
    except _USER_ERRORS as e:
        raise HTTPException(422, str(e)) from e
    return {"id": sid}


@router.patch("/sources/{source_id}")
def patch_source(source_id: int, body: ActiveIn, settings: Settings = Depends(get_app_settings)):
    if not store.set_source_active(settings.db_path, source_id, body.active):
        raise not_found("공급원")
    return {"ok": True}


class ManualQuoteIn(BaseModel):
    price: str = Field(min_length=1, max_length=40)       # 문자열로 받아 Decimal로 검증한다
    price_type: str
    as_of: datetime
    note: str | None = Field(default=None, max_length=200)


@router.post("/sources/{source_id}/manual-quote")
def manual_quote(source_id: int, body: ManualQuoteIn, settings: Settings = Depends(get_app_settings)):
    as_of = body.as_of if body.as_of.tzinfo else body.as_of.replace(tzinfo=timezone.utc)
    try:
        q = manual.record(settings.db_path, source_id, price=body.price, price_type=body.price_type, as_of=as_of,
                          note=body.note)
    except manual.StaleManualQuote as e:
        raise HTTPException(409, str(e) or "더 최근 시각의 수동 시세가 이미 있습니다.") from e
    except _USER_ERRORS as e:
        raise HTTPException(422, str(e)) from e
    return {"price": str(q.price), "price_type": body.price_type}


class CollectIn(BaseModel):
    provider: str


@router.post("/collect")
def collect(body: CollectIn, settings: Settings = Depends(get_app_settings)):
    """'지금 수집' — 요청 스레드에서 외부 호출을 하지 않고 market 슬롯의 작업으로 등록한다"""
    mod = _provider(body.provider)
    if body.provider == manual.NAME:
        raise HTTPException(422, "수동 입력 공급원은 수집 대상이 아닙니다.")
    if not mod.is_configured():
        raise HTTPException(409, "공급원 인증정보가 설정되어 있지 않습니다.")
    job_id, created = runner.enqueue_manual(settings.db_path, body.provider)
    return {"job_id": job_id, "created": created}


# 공급원별 기본값 (검색·확인 결과가 없거나 인증정보가 없을 때 사용)
_DEFAULTS = {
    "kis_kr": {"asset_class": "KR_STOCK", "currency": "KRW", "exchange": "XKRX", "country": "KR"},
    "kis_overseas": {"asset_class": "US_STOCK", "currency": "USD", "exchange": "XNAS", "country": "US"},
    "upbit": {"asset_class": "CRYPTO", "currency": "KRW"},
    "frankfurter": {"asset_class": "FX"},
    "cardmochi": {"asset_class": "CARD_BOX", "currency": "JPY"},
    "manual": {"asset_class": "CARD_BOX", "currency": "KRW"},
}


class RegisterIn(BaseModel):
    provider: str = Field(min_length=1, max_length=32)
    external_id: str = Field(min_length=1, max_length=200)
    name: str | None = Field(default=None, max_length=200)
    asset_class: str | None = Field(default=None, max_length=20)
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    exchange: str | None = None
    country: str | None = None


@router.post("/register")
async def register(body: RegisterIn, settings: Settings = Depends(get_app_settings)):
    """상품과 공급원을 한 번에 등록한다. 공급원이 확인해 주면 그 값을, 아니면 기본값을 쓰고 입력값이 우선한다."""
    mod = _provider(body.provider)
    db = settings.db_path
    if any(r.provider == body.provider and r.external_id == body.external_id
           for r in store.load_sources(db, active_only=False)):
        raise HTTPException(409, "이미 등록된 상품입니다.")
    info: dict[str, Any] = dict(_DEFAULTS.get(body.provider, {}))
    validate = getattr(mod, "validate", None)
    if validate is not None and body.provider != "cardmochi" and mod.is_configured():
        try:
            p = await run_in_threadpool(validate, body.external_id, db)
        except _USER_ERRORS as e:
            raise HTTPException(422, str(e)) from e
        except Exception as e:
            raise HTTPException(502, f"공급원 확인 실패: {type(e).__name__}") from e
        info.update({k: v for k, v in {"name": p.name, "asset_class": p.asset_class, "currency": p.currency,
                                       "exchange": p.exchange, "country": p.country}.items() if v})
    elif body.provider == "frankfurter":
        info["currency"] = body.external_id.partition("/")[2] or None
    info.update({k: v for k, v in body.model_dump(exclude={"provider", "external_id"}).items() if v})
    info.setdefault("name", body.external_id)
    if not info.get("currency"):
        raise HTTPException(422, "통화를 입력해 주세요.")
    try:
        iid = await run_in_threadpool(lambda: store.create_instrument(
            db, asset_class=info["asset_class"], name=info["name"], currency=info["currency"],
            exchange=info.get("exchange"), country=info.get("country")))
    except _USER_ERRORS as e:
        raise HTTPException(422, str(e)) from e
    try:
        sid = await run_in_threadpool(store.add_source, db, iid, body.provider, body.external_id, {})
    except _USER_ERRORS as e:
        store.set_instrument_active(db, iid, False)      # 고아 상품이 남지 않게 비활성화
        raise HTTPException(422, str(e)) from e
    return {"instrument_id": iid, "source_id": sid}
