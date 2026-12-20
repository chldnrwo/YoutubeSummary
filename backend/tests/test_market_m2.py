"""M2: 업비트·Frankfurter provider(Mock), 엔진, 평가가"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backend.market import engine, http, store, valuation
from backend.market.models import FetchResult, PriceType, Session, utcnow
from backend.market.providers import PROVIDERS, frankfurter, upbit

UTC = timezone.utc


def dt(s):
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


def _upbit_row(m, price, ts=1766188800000):
    return {"market": m, "trade_price": Decimal(price), "trade_timestamp": ts}


@pytest.fixture()
def fake_http(monkeypatch):
    calls = []
    script = {}

    def fake(method, url, **kw):
        calls.append((url, kw.get("params")))
        r = script[(url, tuple(sorted((kw.get("params") or {}).items())))]
        if isinstance(r, Exception):
            raise r
        return http.HttpResult(r, 200, {})

    monkeypatch.setattr(http, "request_json", fake)
    fake.calls, fake.script = calls, script
    return fake


def _ticker(fake, markets, payload):
    fake.script[("https://api.upbit.com/v1/ticker", (("markets", ",".join(markets)),))] = payload


def _inst(db, provider, ext, cls, cur, name=None):
    iid = store.create_instrument(db, asset_class=cls, name=name or ext, currency=cur)
    sid = store.add_source(db, iid, provider, ext)
    return iid, sid


def test_upbit_batch_one_call_and_validation(empty_db, fake_http):
    _inst(empty_db, "upbit", "KRW-BTC", "CRYPTO", "KRW")
    _inst(empty_db, "upbit", "KRW-ETH", "CRYPTO", "KRW")
    _inst(empty_db, "upbit", "KRW-XRP", "CRYPTO", "KRW")
    _ticker(fake_http, ["KRW-BTC", "KRW-ETH", "KRW-XRP"],
            [_upbit_row("KRW-BTC", "62865000.00000000"), _upbit_row("KRW-ETH", "NaN"), _upbit_row("KRW-ETH", "0")])
    s = engine.collect(empty_db, "upbit")
    assert len(fake_http.calls) == 1                       # 종목 수와 무관하게 호출 1회
    assert s.ok == 1 and s.failed == 2                     # ETH(검증 실패)·XRP(응답 누락)
    q = store.latest_quotes(empty_db)
    assert len(q) == 1 and q[0]["price"] == "62865000" and q[0]["session"] == "continuous"
    assert q[0]["as_of_basis"] == "source" and q[0]["as_of"].startswith("2025-12-20T")
    h = store.health_rows(empty_db)
    assert sorted(v["fail_streak"] for v in h.values()) == [0, 1, 1]


def test_upbit_invalid_market_isolated_on_404(empty_db, monkeypatch):
    _inst(empty_db, "upbit", "KRW-BTC", "CRYPTO", "KRW")
    _inst(empty_db, "upbit", "KRW-ZZZ", "CRYPTO", "KRW")

    def fake(method, url, **kw):
        m = kw["params"]["markets"]
        if "ZZZ" in m:
            raise http.HttpError("HTTP 404", status=404)
        return http.HttpResult([_upbit_row("KRW-BTC", "100")], 200, {})

    monkeypatch.setattr(http, "request_json", fake)
    s = engine.collect(empty_db, "upbit")
    assert s.ok == 1 and s.failed == 1


def test_failure_keeps_last_good(empty_db, fake_http):
    _, sid = _inst(empty_db, "upbit", "KRW-BTC", "CRYPTO", "KRW")
    _ticker(fake_http, ["KRW-BTC"], [_upbit_row("KRW-BTC", "100")])
    t0 = dt("2026-12-20T10:00:00")
    engine.collect(empty_db, "upbit", clock=lambda: t0)
    _ticker(fake_http, ["KRW-BTC"], http.HttpError("HTTP 500"))
    s = engine.collect(empty_db, "upbit", clock=lambda: t0 + timedelta(minutes=10))
    assert s.failed == 1
    assert store.latest_quotes(empty_db)[0]["price"] == "100"
    assert store.health_rows(empty_db)[sid]["fail_streak"] == 1


def test_late_older_collect_does_not_overwrite(empty_db, fake_http):
    _inst(empty_db, "upbit", "KRW-BTC", "CRYPTO", "KRW")
    _ticker(fake_http, ["KRW-BTC"], [_upbit_row("KRW-BTC", "200", 1766188800000 + 600000)])
    engine.collect(empty_db, "upbit", clock=lambda: dt("2026-12-20T10:10:00"))
    _ticker(fake_http, ["KRW-BTC"], [_upbit_row("KRW-BTC", "100", 1766188800000)])
    engine.collect(empty_db, "upbit", clock=lambda: dt("2026-12-20T10:00:00"))   # 늦게 끝난 옛 요청
    assert store.latest_quotes(empty_db)[0]["price"] == "200"


def test_unknown_provider_and_inactive_skipped(empty_db, fake_http):
    iid, sid = _inst(empty_db, "mystery", "x1", "CARD", "KRW")
    assert engine.collect(empty_db, "mystery").skipped == "unknown_provider"
    _, sid2 = _inst(empty_db, "upbit", "KRW-BTC", "CRYPTO", "KRW")
    store.set_source_active(empty_db, sid2, False)
    s = engine.collect(empty_db, "upbit")
    assert s.total == 0 and fake_http.calls == []


def test_provider_exception_does_not_break_engine(empty_db, monkeypatch):
    _inst(empty_db, "upbit", "KRW-BTC", "CRYPTO", "KRW")
    monkeypatch.setattr(upbit, "fetch", lambda refs, db: (_ for _ in ()).throw(RuntimeError("boom appkey=SECRET123456")))
    s = engine.collect(empty_db, "upbit")
    assert s.failed == 1
    assert "SECRET123456" not in str(store.health_rows(empty_db))


def test_frankfurter_reference_and_weekend_date(empty_db, fake_http):
    iid, sid = _inst(empty_db, "frankfurter", "USD/KRW", "FX", "KRW", "USD/KRW")
    _inst(empty_db, "frankfurter", "USD/JPY", "FX", "JPY", "USD/JPY")
    _inst(empty_db, "frankfurter", "JPY/KRW", "FX", "KRW", "JPY/KRW")
    fake_http.script[("https://api.frankfurter.dev/v1/latest", (("base", "USD"), ("symbols", "JPY,KRW")))] = {
        "date": "2026-12-18", "rates": {"JPY": Decimal("161.5"), "KRW": Decimal("1345.05")}}
    fake_http.script[("https://api.frankfurter.dev/v1/latest", (("base", "JPY"), ("symbols", "KRW")))] = {
        "date": "2026-12-18", "rates": {"KRW": Decimal("8.3285")}}
    s = engine.collect(empty_db, "frankfurter", clock=lambda: dt("2026-12-20T09:00:00"))    # 일요일 수집
    assert s.ok == 3 and len(fake_http.calls) == 2                                          # 기준 통화별 1회
    q = {r["source_id"]: r for r in store.latest_quotes(empty_db)}[sid]
    assert q["price_type"] == "reference" and q["session"] == "none" and q["price"] == "1345.05"
    assert q["currency"] == "KRW" and q["as_of_basis"] == "session_close"
    assert store.fx_rate_on(empty_db, sid, "2026-12-20")["date"] == "2026-12-18"           # 수집일이 아닌 기준일


def test_frankfurter_bad_pair_and_bad_rate(empty_db, fake_http):
    _inst(empty_db, "frankfurter", "USDKRW", "FX", "KRW")
    _inst(empty_db, "frankfurter", "USD/EUR", "FX", "EUR")
    fake_http.script[("https://api.frankfurter.dev/v1/latest", (("base", "USD"), ("symbols", "EUR")))] = {
        "date": "2026-12-18", "rates": {"EUR": Decimal("0")}}
    s = engine.collect(empty_db, "frankfurter")
    assert s.ok == 0 and s.failed == 2 and store.latest_quotes(empty_db) == []


def test_valuation_priority_and_stale(empty_db, fake_http):
    iid, sid = _inst(empty_db, "upbit", "KRW-BTC", "CRYPTO", "KRW")
    _ticker(fake_http, ["KRW-BTC"], [_upbit_row("KRW-BTC", "100", int(dt("2026-12-20T10:00:00").timestamp() * 1000))])
    engine.collect(empty_db, "upbit", clock=lambda: dt("2026-12-20T10:00:05"))
    v = valuation.pick(empty_db, iid, now=dt("2026-12-20T10:05:00"))
    assert v["price"] == "100" and v["stale"] is False and v["provider"] == "upbit" and v["as_of_basis"] == "source"
    v = valuation.pick(empty_db, iid, now=dt("2026-12-20T12:00:00"))
    assert v["stale"] is True and v["price"] == "100"           # 값은 유지하고 stale 표시
    assert valuation.pick(empty_db, 9999) is None


def test_fake_provider_needs_no_engine_or_schema_change(empty_db, monkeypatch):
    """공급원 추가 = 모듈 + PROVIDERS 한 줄. 엔진·스키마·마이그레이션은 그대로."""
    from types import SimpleNamespace
    from backend.market.models import AsOfBasis, Quote, ProductInfo

    def fetch(refs, db):
        return [FetchResult(r, quotes=(Quote(Decimal("55000"), "KRW", PriceType.ASK, Session.NONE, None,
                                             AsOfBasis.OBSERVED),)) for r in refs]
    fake = SimpleNamespace(NAME="fakeprov", ASSET_CLASSES=("CARD_BOX",), PRICE_TYPES=(PriceType.ASK,), EDITIONS=None,
                           is_configured=lambda: True, fetch=fetch,
                           validate=lambda e, db: ProductInfo(e, e, "KRW", "CARD_BOX"), search=lambda q, db: [])
    monkeypatch.setitem(PROVIDERS, "fakeprov", fake)
    iid, sid = _inst(empty_db, "fakeprov", "box-1", "CARD_BOX", "KRW")
    assert engine.collect(empty_db, "fakeprov").ok == 1
    v = valuation.pick(empty_db, iid, now=utcnow())
    assert v["price_type"] == "ask" and v["provider"] == "fakeprov"
