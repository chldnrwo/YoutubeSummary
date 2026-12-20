"""M4: CardMochi(Mock)·수동 입력 — 실연동 검증은 M4-L"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from backend.market import engine, http, ratelimit, store, valuation
from backend.market.models import InvalidValue
from backend.market.providers import cardmochi, manual

UTC = timezone.utc
KEY = "cm_live_FAKEKEY0123456789abcdef"


def dt(s):
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


@pytest.fixture()
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("CARDMOCHI_API_KEY", KEY)
    monkeypatch.setenv("MARKET_STATE_DIR", str(tmp_path / "state"))


def item(id_, value, date="2026-12-14", kind="sealed", cur="JPY", conf="high"):
    return {"id": id_, "kind": kind, "sealedKind": "box", "name": {"en": f"Box {id_}", "ja": f"箱{id_}"},
            "price": {"jp": None if value is None else {"value": value, "currency": cur, "confidence": conf, "date": date, "approx": False},
                      "us": None, "eu": None}}


class FakeCM:
    def __init__(self, monkeypatch):
        self.calls, self.published, self.items = [], "2026-12-14", []
        self.sealed_error = None
        monkeypatch.setattr(http, "request_json", self)

    def __call__(self, method, url, *, db, hosts, check=None, bucket=None, also=(), params=None, headers=None, **kw):
        path = http.validate_target(method, url, hosts, check)
        self.calls.append({"path": path, "params": params, "headers": headers or {}, "bucket": bucket, "also": also})
        if path.endswith("/meta"):
            return http.HttpResult({"data": {"published": self.published}}, 200, {})
        if self.sealed_error:
            raise self.sealed_error
        return http.HttpResult({"data": self.items, "meta": {}}, 200, {})

    def sealed_calls(self):
        return [c for c in self.calls if c["path"].endswith("/sealed")]


@pytest.fixture()
def cm(monkeypatch, env):
    return FakeCM(monkeypatch)


def _box(db, ext, meta=None, cur="JPY"):
    iid = store.create_instrument(db, asset_class="CARD_BOX", name=ext, currency=cur, meta=meta)
    return iid, store.add_source(db, iid, "cardmochi", ext)


def test_one_sealed_call_serves_all_products(empty_db, cm):
    for i in ("sv9-box", "sv8-box", "sv7-box"):
        _box(empty_db, i)
    cm.items = [item("sv9-box", 7800), item("sv8-box", 6500), item("sv7-box", 9000), item("other", 1)]
    s = engine.collect(empty_db, "cardmochi")
    assert s.ok == 3 and len(cm.sealed_calls()) == 1                      # 상품 수와 무관하게 호출 1회
    c = cm.sealed_calls()[0]
    assert c["params"] == {"game": "pokemon"} and c["headers"] == {"Authorization": f"Bearer {KEY}"}   # 키는 헤더로만
    assert c["bucket"] is ratelimit.CARDMOCHI and c["also"] == (ratelimit.CARDMOCHI_SET,)        # 호출·세트 읽기 모두 집계
    q = {r["source_id"]: r for r in store.latest_quotes(empty_db)}
    r = next(iter(q.values()))
    assert (r["price_type"], r["session"], r["currency"], r["as_of_basis"]) == ("estimate", "none", "JPY", "source")
    assert r["as_of"].startswith("2026-12-13T15:00")                       # 2026-12-14 00:00 JST
    assert json.loads(r["extra_json"])["confidence"] == "high"


def test_meta_unchanged_skips_sealed_call(empty_db, cm):
    _box(empty_db, "sv9-box")
    cm.items = [item("sv9-box", 7800)]
    engine.collect(empty_db, "cardmochi")
    assert len(cm.sealed_calls()) == 1
    s = engine.collect(empty_db, "cardmochi")                               # published 동일 → 호출 생략
    assert len(cm.sealed_calls()) == 1 and s.skipped == "unchanged"
    cm.published = "2026-12-21"
    engine.collect(empty_db, "cardmochi")                                   # 갱신됨 → 다시 호출
    assert len(cm.sealed_calls()) == 2
    _box(empty_db, "new-box")                                               # 새 상품은 시세가 없으니 published가 같아도 호출
    cm.items.append(item("new-box", 5000))
    engine.collect(empty_db, "cardmochi")
    assert len(cm.sealed_calls()) == 3


def test_partial_failure_not_marking_published(empty_db, cm):
    _box(empty_db, "good")
    _box(empty_db, "missing")
    cm.items = [item("good", 100)]
    s = engine.collect(empty_db, "cardmochi")
    assert (s.ok, s.failed) == (1, 1)
    engine.collect(empty_db, "cardmochi")
    assert len(cm.sealed_calls()) == 2                                      # 실패가 있으면 published를 기록하지 않아 재시도


def test_validation_and_card_kind(empty_db, cm):
    for i in ("nullprice", "card1", "usd", "zero"):
        _box(empty_db, i)
    cm.items = [item("nullprice", None), item("card1", 100, kind="card"), item("usd", 100, cur="USD"), item("zero", 0)]
    s = engine.collect(empty_db, "cardmochi")
    assert s.ok == 0 and s.failed == 4 and store.latest_quotes(empty_db) == []


def test_korean_edition_rejected_without_call(empty_db, cm):
    _box(empty_db, "kr-box", meta={"edition": "kr"}, cur="KRW")
    s = engine.collect(empty_db, "cardmochi")
    assert s.failed == 1 and "일본판 전용" in s.errors[0] and cm.calls == []


def test_quota_exceeded_is_skip_not_failure(empty_db, cm):
    _, sid = _box(empty_db, "b")
    cm.sealed_error = ratelimit.QuotaExceeded("cardmochi_set", 40, "month")
    s = engine.collect(empty_db, "cardmochi")
    assert s.skipped == "quota" and store.health_rows(empty_db) == {}


def test_http_errors_recorded_and_key_masked(empty_db, cm):
    _, sid = _box(empty_db, "b")
    cm.sealed_error = http.HttpError(f"HTTP 401 Bearer {KEY}", status=401)
    s = engine.collect(empty_db, "cardmochi")
    assert s.failed == 1
    assert KEY not in json.dumps(store.health_rows(empty_db)) and KEY not in str(s.errors)


def test_only_allowed_paths(empty_db, cm):
    for p in ("/api/v1/cards", "/api/v1/webhooks", "/api/v1/bulk/pokemon", "/api/v1/feedback"):
        with pytest.raises(http.HostNotAllowed):
            cardmochi._check("GET", p)
    cardmochi._check("GET", "/api/v1/sealed/")
    with pytest.raises(http.HostNotAllowed):
        cardmochi._check("POST", "/api/v1/sealed")
    with pytest.raises(http.HostNotAllowed):
        http.validate_target("GET", "https://evil.example.com/api/v1/sealed", cardmochi.HOSTS, cardmochi._check)


def test_not_configured_without_key(empty_db, monkeypatch):
    monkeypatch.delenv("CARDMOCHI_API_KEY", raising=False)
    _box(empty_db, "b")
    assert engine.collect(empty_db, "cardmochi").skipped == "not_configured"


# ------------------------------------------------------------------ 수동 입력
def _manual_src(db, cur="KRW"):
    iid = store.create_instrument(db, asset_class="CARD_BOX", name="한국판 박스", currency=cur, meta={"edition": "kr"})
    return iid, store.add_source(db, iid, "manual", "kr-box-1")


def test_manual_price_types_and_validation(empty_db):
    iid, sid = _manual_src(empty_db)
    now = dt("2026-12-20T10:00:00")
    manual.record(empty_db, sid, price="85000", price_type="ask", as_of=dt("2026-12-20T09:00:00"), now=now)
    manual.record(empty_db, sid, price="78000", price_type="trade", as_of=dt("2026-12-19T09:00:00"), now=now)   # 유형별로 독립
    rows = {r["price_type"]: r for r in store.latest_quotes(empty_db, [sid])}
    assert rows["ask"]["price"] == "85000" and rows["trade"]["price"] == "78000" and rows["trade"]["session"] == "none"
    for bad in ("reference", "bogus", ""):
        with pytest.raises(InvalidValue):
            manual.record(empty_db, sid, price="1", price_type=bad, as_of=dt("2026-12-20T09:00:00"), now=now)
    for bad_price in ("-1", "0", "1e3", "1,000", "abc", None, 1.5):
        with pytest.raises(InvalidValue):
            manual.record(empty_db, sid, price=bad_price, price_type="trade", as_of=dt("2026-12-20T09:00:00"), now=now)
    with pytest.raises(InvalidValue, match="미래"):
        manual.record(empty_db, sid, price="1", price_type="trade", as_of=dt("2026-12-21T09:00:00"), now=now)
    with pytest.raises(InvalidValue):
        manual.record(empty_db, sid, price="1", price_type="trade", as_of=datetime(2026, 12, 20, 9, 0), now=now)   # naive


def test_manual_older_rejected_equal_is_correction(empty_db):
    _, sid = _manual_src(empty_db)
    now = dt("2026-12-20T10:00:00")
    t = dt("2026-12-20T09:00:00")
    manual.record(empty_db, sid, price="80000", price_type="trade", as_of=t, now=now)
    with pytest.raises(manual.StaleManualQuote):
        manual.record(empty_db, sid, price="70000", price_type="trade", as_of=t - timedelta(days=1), now=now)
    manual.record(empty_db, sid, price="81000", price_type="trade", as_of=t, now=now + timedelta(minutes=1))     # 정정
    assert store.latest_quotes(empty_db, [sid])[0]["price"] == "81000"


def test_manual_rejects_other_provider_source_and_is_not_collected(empty_db, cm):
    _, other = _box(empty_db, "x")
    with pytest.raises(InvalidValue):
        manual.record(empty_db, other, price="1", price_type="trade", as_of=dt("2026-12-20T09:00:00"))
    _manual_src(empty_db)
    s = engine.collect(empty_db, "manual")
    assert s.skipped == "manual_only" and store.health_rows(empty_db) == {}


def test_valuation_prefers_trade_then_estimate_then_ask(empty_db):
    iid, sid = _manual_src(empty_db)
    now = dt("2026-12-20T10:00:00")
    manual.record(empty_db, sid, price="85000", price_type="ask", as_of=dt("2026-12-20T09:00:00"), now=now)
    assert valuation.pick(empty_db, iid, now=now)["price_type"] == "ask"
    manual.record(empty_db, sid, price="80000", price_type="estimate", as_of=dt("2026-12-19T09:00:00"), now=now)
    assert valuation.pick(empty_db, iid, now=now)["price_type"] == "estimate"
    manual.record(empty_db, sid, price="78000", price_type="trade", as_of=dt("2026-12-18T09:00:00"), now=now)
    v = valuation.pick(empty_db, iid, now=now)
    assert v["price_type"] == "trade" and v["provider"] == "manual" and v["stale"] is False        # 호가보다 실거래 우선
    v = valuation.pick(empty_db, iid, now=now + timedelta(days=30))
    assert v["stale"] is True                                                                          # 14일 초과 → stale 표시
