"""M5: Worker 전용 슬롯·스케줄 등록(once 키·휴장일·종가 따라잡기)·market_collect 핸들러·관리자 API (모두 Mock)"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.core.config import build_settings
from backend.market import runner, store
from backend.market.models import AsOfBasis, FetchResult, PriceType, Quote, Session
from backend.market.providers import PROVIDERS
from backend.services import jobs as jobq
from backend.worker import MARKET_TYPES, Worker

ORIGIN = "http://testserver"
UTC = timezone.utc


def _settings(db: Path, tmp_path: Path, admin: str | None = None):
    env = {"APP_ENV": "test", "INSIGHT_DB_PATH": str(db), "CHROMA_PATH": str(tmp_path / "chroma"),
           "INSIGHT_CONFIG_PATH": str(tmp_path / "config.json"), "LLM_MODE": "mock", "DEV_LOGIN": "1",
           "PUBLIC_ORIGIN": ORIGIN}
    if admin:
        env["ADMIN_CHANNEL_IDS"] = admin
    return build_settings(env)


def _jobs(db: Path) -> list[dict]:
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    return [dict(r) for r in c.execute("SELECT * FROM jobs WHERE type='market_collect' ORDER BY id")]


def _fake_provider(name="fakeq", ok=True):
    m = ModuleType(name)
    m.NAME, m.ASSET_CLASSES, m.PRICE_TYPES, m.EDITIONS = name, ("KR_STOCK",), (PriceType.TRADE,), None
    m.is_configured = lambda: True
    m.validate = lambda external_id, db: SimpleNamespace(external_id=external_id)
    m.search = lambda q, db: []

    def fetch(refs, db):
        if not ok:
            return [FetchResult(r, error="boom") for r in refs]
        return [FetchResult(r, quotes=(Quote(Decimal("1234"), r.currency, PriceType.TRADE, Session.REGULAR,
                                             None, AsOfBasis.OBSERVED),)) for r in refs]
    m.fetch = fetch
    return m


# ---------------------------------------------------------------- Worker 슬롯
def test_market_jobs_only_taken_by_market_slot(empty_db, tmp_path):
    w = Worker(_settings(empty_db, tmp_path))
    assert "market_collect" not in w.general_types and MARKET_TYPES == ["market_collect"]
    jobq.enqueue(empty_db, "market_collect", {"provider": "upbit"}, dedupe_key="k1")
    assert jobq.claim(empty_db, "g0", 60, w.general_types) is None          # 영상 분석 슬롯은 가져가지 않음
    assert jobq.claim(empty_db, "s0", 60, ["fetch_stock", "scheduled_stock_fetch"]) is None
    assert jobq.claim(empty_db, "m0", 60, MARKET_TYPES)["type"] == "market_collect"


# ---------------------------------------------------------------- 스케줄 등록
def test_enqueue_due_once_keys_and_holiday(empty_db):
    mon = datetime(2026, 12, 21, 1, 3, tzinfo=UTC)        # 월요일 10:03 KST
    n = runner.enqueue_due(empty_db, mon)
    kinds = sorted((j["payload_json"].split('"provider": "')[1].split('"')[0]) for j in _jobs(empty_db))
    assert n == 3 and kinds == ["cardmochi", "kis_kr", "upbit"]
    assert runner.enqueue_due(empty_db, mon) == 0          # 멱등(once 키)
    assert runner.enqueue_due(empty_db, datetime(2026, 12, 21, 1, 4, tzinfo=UTC)) == 0   # 같은 슬롯 중복 없음

    sun = datetime(2026, 12, 20, 1, 3, tzinfo=UTC)        # 일요일: 국내 슬롯 없음
    before = len(_jobs(empty_db))
    runner.enqueue_due(empty_db, sun)
    assert not any('"kis_kr"' in j["payload_json"] and "2026-12-20" in j["payload_json"] for j in _jobs(empty_db))
    assert len(_jobs(empty_db)) >= before                  # upbit 슬롯만 추가될 수 있음


def test_missed_close_is_caught_up_but_old_tick_is_not(empty_db):
    now = datetime(2026, 12, 21, 7, 30, tzinfo=UTC)       # 16:30 KST — 15:40 종가 실행 후 50분
    runner.enqueue_due(empty_db, now)
    kr = [j for j in _jobs(empty_db) if '"kis_kr"' in j["payload_json"]]
    assert len(kr) == 1 and '"kind": "close"' in kr[0]["payload_json"] and kr[0]["max_attempts"] == 3
    runner.enqueue_due(empty_db, datetime(2026, 12, 21, 9, 0, tzinfo=UTC))   # 18:00 KST — 종가 유예(2h) 안이지만 이미 등록됨
    assert len([j for j in _jobs(empty_db) if '"kis_kr"' in j["payload_json"]]) == 1
    tick = runner.slot_kind("kis_kr", datetime(2026, 12, 21, 1, 0, tzinfo=UTC))
    assert tick == "tick"


def test_manual_collect_dedupes_active_jobs(empty_db):
    a = runner.enqueue_manual(empty_db, "upbit")
    b = runner.enqueue_manual(empty_db, "upbit")
    assert a[0] == b[0] and a[1] is True and b[1] is False


# ---------------------------------------------------------------- 핸들러
def test_handler_collects_and_unknown_provider_is_skipped(empty_db, tmp_path, monkeypatch):
    monkeypatch.setitem(PROVIDERS, "fakeq", _fake_provider())
    iid = store.create_instrument(empty_db, asset_class="KR_STOCK", name="가짜", currency="KRW")
    sid = store.add_source(empty_db, iid, "fakeq", "X1")
    store.add_source(empty_db, iid, "gone", "Y1")
    runner.enqueue_manual(empty_db, "fakeq")
    runner.enqueue_manual(empty_db, "gone")
    Worker(_settings(empty_db, tmp_path)).drain(10)
    rows = {r["dedupe_key"]: r for r in _jobs(empty_db)}
    assert rows["market:fakeq:manual"]["status"] == "done"
    assert '"skipped": "unknown_provider"' in rows["market:gone:manual"]["result_json"]
    q = store.latest_quotes(empty_db, [sid])
    assert len(q) == 1 and q[0]["price"] == "1234" and q[0]["as_of_basis"] == "observed"


def test_close_run_total_failure_is_retried(empty_db, tmp_path, monkeypatch):
    monkeypatch.setitem(PROVIDERS, "fakeq", _fake_provider(ok=False))
    iid = store.create_instrument(empty_db, asset_class="KR_STOCK", name="가짜", currency="KRW")
    store.add_source(empty_db, iid, "fakeq", "X1")
    jobq.enqueue(empty_db, "market_collect", {"provider": "fakeq", "kind": "close"}, dedupe_key="c1", max_attempts=3)
    w = Worker(_settings(empty_db, tmp_path))
    assert w.run_one("m0", MARKET_TYPES) is True
    j = _jobs(empty_db)[0]
    assert j["status"] != "done" and j["attempts"] >= 1                     # 실패로 기록되어 재시도 대기
    health = store.health_rows(empty_db)
    assert next(iter(health.values()))["fail_streak"] == 1


# ---------------------------------------------------------------- API
class Api:
    def __init__(self, client: TestClient):
        self.c = client
        self.c.get("/api/auth/me")

    def _h(self):
        return {"Origin": ORIGIN, "X-CSRF-Token": self.c.cookies.get("csrf_token", "")}

    def get(self, url):
        return self.c.get(url)

    def post(self, url, json=None):
        return self.c.post(url, json=json, headers=self._h())

    def patch(self, url, json=None):
        return self.c.patch(url, json=json, headers=self._h())

    def login(self):
        assert self.post("/api/auth/dev-login", json={"user_id": 1}).status_code == 200
        return self


def _api(synth_db, tmp_path, admin):
    from backend.api.main import create_app

    return TestClient(create_app(_settings(synth_db, tmp_path, admin)))


def test_api_requires_admin_and_csrf(synth_db, tmp_path):
    with _api(synth_db, tmp_path, "UC2") as client:                        # 사용자 1(UC1)은 관리자가 아님
        api = Api(client).login()
        for url in ("/api/market/instruments", "/api/market/status"):
            assert api.get(url).status_code == 403
        assert api.post("/api/market/collect", {"provider": "upbit"}).status_code == 403
    with _api(synth_db, tmp_path, "UC1") as client:
        anon = TestClient(client.app)
        assert anon.get("/api/market/instruments").status_code == 401           # 비로그인
        api = Api(client).login()
        assert api.get("/api/market/instruments").status_code == 200
        r = client.post("/api/market/instruments", json={"asset_class": "KR_STOCK", "name": "x", "currency": "KRW"},
                        headers={"Origin": ORIGIN})                              # CSRF 토큰 없음
        assert r.status_code == 403


def test_api_manual_flow_and_errors(synth_db, tmp_path):
    with _api(synth_db, tmp_path, "UC1") as client:
        api = Api(client).login()
        iid = api.post("/api/market/instruments", {"asset_class": "CARD_BOX", "name": "한국판 박스", "currency": "KRW",
                                                   "country": "KR"}).json()["id"]
        assert api.post("/api/market/instruments", {"asset_class": "bad", "name": "x", "currency": "KRW"}).status_code == 422
        assert api.post(f"/api/market/instruments/{iid}/sources",
                        {"provider": "nope", "external_id": "a"}).status_code == 422       # 모르는 공급원
        sid = api.post(f"/api/market/instruments/{iid}/sources", {"provider": "manual", "external_id": "box-1"}).json()["id"]
        assert api.post(f"/api/market/instruments/{iid}/sources",
                        {"provider": "manual", "external_id": "box-1"}).status_code == 422   # 중복

        body = {"price": "89000", "price_type": "ask", "as_of": "2026-12-19T00:00:00Z"}
        assert api.post(f"/api/market/sources/{sid}/manual-quote", body).status_code == 200
        older = {**body, "as_of": "2026-12-18T00:00:00Z"}
        assert api.post(f"/api/market/sources/{sid}/manual-quote", older).status_code == 409
        assert api.post(f"/api/market/sources/{sid}/manual-quote", {**body, "price": "1e3"}).status_code == 422
        assert api.post(f"/api/market/sources/{sid}/manual-quote", {**body, "price_type": "reference"}).status_code == 422

        item = next(i for i in api.get("/api/market/instruments").json()["items"] if i["id"] == iid)
        assert item["valuation"]["price"] == "89000" and item["valuation"]["price_type"] == "ask"
        assert item["sources"][0]["quotes"][0]["estimated_time"] is False
        assert api.get(f"/api/market/instruments/{iid}/history?days=30").status_code == 200
        assert api.get("/api/market/instruments/9999/history").status_code == 404


def test_api_collect_status_and_unknown_provider(synth_db, tmp_path, monkeypatch):
    monkeypatch.setitem(PROVIDERS, "fakeq", _fake_provider())
    with _api(synth_db, tmp_path, "UC1") as client:
        api = Api(client).login()
        iid = api.post("/api/market/instruments", {"asset_class": "KR_STOCK", "name": "가짜", "currency": "KRW"}).json()["id"]
        assert api.post(f"/api/market/instruments/{iid}/sources", {"provider": "fakeq", "external_id": "X"}).status_code == 200
        store.add_source(synth_db, iid, "removed", "Z")                       # 코드에서 빠진 공급원의 행
        r1 = api.post("/api/market/collect", {"provider": "fakeq"}).json()
        r2 = api.post("/api/market/collect", {"provider": "fakeq"}).json()
        assert r1["created"] is True and r2["created"] is False and r1["job_id"] == r2["job_id"]
        assert api.post("/api/market/collect", {"provider": "manual"}).status_code == 422
        assert api.post("/api/market/collect", {"provider": "nope"}).status_code == 422
        st = api.get("/api/market/status").json()
        assert st["unknown_providers"] == ["removed"]
        assert {p["name"] for p in st["providers"]} >= {"upbit", "kis_kr", "manual"}
        assert "access_token" not in str(st) and set(st["kis_token"]) <= {"issued", "env", "expires_at"}
        assert api.get("/api/market/fx?date=2026-12-19").status_code == 200
        assert api.get("/api/market/fx?date=bad").status_code == 422


def test_api_register_one_step(synth_db, tmp_path, monkeypatch):
    monkeypatch.setitem(PROVIDERS, "fakeq", _fake_provider())
    import backend.services.market_fetch_core as core
    monkeypatch.setattr(core, "search_stocks", lambda q, limit=0: [{"symbol": "005930", "name": "삼성전자"}])
    with _api(synth_db, tmp_path, "UC1") as client:
        api = Api(client).login()
        r = api.get("/api/market/search?provider=kis_kr&q=삼성").json()["items"]
        assert r[0]["external_id"] == "005930" and r[0]["exchange"] == "XKRX"
        # 인증정보가 없는 KIS도 기본값으로 등록된다(검증은 건너뜀). 입력한 이름이 우선
        ok = api.post("/api/market/register", {"provider": "kis_kr", "external_id": "005930", "name": "삼성전자"})
        assert ok.status_code == 200
        assert api.post("/api/market/register", {"provider": "kis_kr", "external_id": "005930"}).status_code == 409
        fx = api.post("/api/market/register", {"provider": "frankfurter", "external_id": "USD/KRW"})
        assert fx.status_code == 200
        bad = api.post("/api/market/register", {"provider": "frankfurter", "external_id": "USDKRW"})
        assert bad.status_code == 422                                   # 형식 오류: 고아 상품이 남지 않는다
        man = api.post("/api/market/register", {"provider": "manual", "external_id": "box-9", "name": "한국판 박스"})
        assert man.status_code == 200
        items = api.get("/api/market/instruments").json()["items"]
        names = sorted(i["name"] for i in items if i["active"])
        assert names == sorted(["USD/KRW", "삼성전자", "한국판 박스"])
        assert not any(i["name"] == "USDKRW" and i["active"] for i in items)
        assert api.post("/api/market/register", {"provider": "nope", "external_id": "x"}).status_code == 422
