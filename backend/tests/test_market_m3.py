"""M3: KIS 토큰·클라이언트·국내/해외 provider — 전부 Mock (실연동 검증은 별도: M3-L)"""
from __future__ import annotations

import json
import logging
import os
import stat
import threading
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from backend.market import engine, http, kis_token, ratelimit, store
from backend.market.models import FetchResult
from backend.market.providers import PROVIDERS, kis
from backend.market.redact import mask

UTC = timezone.utc
APPKEY, APPSECRET = "PSFAKEAPPKEY0123456789", "FAKESECRET/abcdefghijklmnopqrstuvwxyz0123456789"


def dt(s):
    return datetime.fromisoformat(s).replace(tzinfo=UTC)


@pytest.fixture()
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("KIS_APP_KEY", APPKEY)
    monkeypatch.setenv("KIS_APP_SECRET", APPSECRET)
    monkeypatch.setenv("KIS_ENV", "real")
    monkeypatch.setenv("MARKET_STATE_DIR", str(tmp_path / "state"))
    return tmp_path / "state"


class FakeKis:
    """http.request_json 대역: 토큰·시세 응답을 스크립트하고 호출을 기록한다"""

    def __init__(self, monkeypatch):
        self.calls: list[dict] = []
        self.token_n = 0
        self.prices: dict[str, str] = {}
        self.fail_with: list[tuple[int, dict]] = []
        monkeypatch.setattr(http, "request_json", self)

    def __call__(self, method, url, *, db, hosts, bucket=None, check=None, params=None, headers=None, json_body=None, **kw):
        path = http.validate_target(method, url, hosts, check)       # 실제 허용 목록 검증을 그대로 거친다
        self.calls.append({"method": method, "url": url, "path": path, "params": params, "headers": headers or {}, "body": json_body})
        if path == "/oauth2/tokenP":
            self.token_n += 1
            return http.HttpResult({"access_token": f"TOKEN-{self.token_n}-abcdefghijklmnop", "expires_in": 86400,
                                    "token_type": "Bearer"}, 200, {})
        if self.fail_with:
            status, body = self.fail_with.pop(0)
            if status >= 400:
                raise http.HttpError(f"HTTP {status}", status=status, code=body.get("msg_cd"))
            return http.HttpResult(body, status, {})
        if path.endswith("inquire-price"):
            sym = params["FID_INPUT_ISCD"]
            return http.HttpResult({"rt_cd": "0", "msg_cd": "MCA00000", "output": {"stck_prpr": self.prices[sym]}}, 200, {})
        sym = params["SYMB"]
        return http.HttpResult({"rt_cd": "0", "output": {"last": self.prices[sym], "base": "190.10"}}, 200, {})


@pytest.fixture()
def fk(monkeypatch, env):
    return FakeKis(monkeypatch)


def _inst(db, provider, ext, cls, cur, mic=None, cc=None):
    iid = store.create_instrument(db, asset_class=cls, name=ext, currency=cur, exchange=mic, country=cc)
    return store.add_source(db, iid, provider, ext)


# ------------------------------------------------------------------ 토큰
def test_token_file_cached_and_permissions(empty_db, env, fk):
    cfg = kis_token.load_config()
    t1 = kis_token.ensure_token(empty_db, cfg)
    t2 = kis_token.ensure_token(empty_db, cfg)
    assert t1 == t2 and fk.token_n == 1                        # 두 번째는 파일 캐시
    path = env / "kis_token.json"
    assert path.exists()
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(env.stat().st_mode) == 0o700
    st = json.loads(path.read_text())
    assert APPKEY not in path.read_text() and APPSECRET not in path.read_text()      # 키 원문은 저장하지 않음
    assert st["appkey_fp"] and st["env"] == "real"
    assert kis_token.token_status(env) == {"issued": True, "env": "real", "expires_at": st["expires_at"]}
    assert t1 not in str(kis_token.token_status(env))


def test_concurrent_issuance_happens_once(empty_db, env, fk):
    cfg = kis_token.load_config()
    results, errs = [], []

    def work():
        try:
            results.append(kis_token.ensure_token(empty_db, cfg))
        except Exception as e:     # pragma: no cover
            errs.append(e)

    ts = [threading.Thread(target=work) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errs and fk.token_n == 1 and len(set(results)) == 1


def test_65s_interval_enforced_between_issues(empty_db, env, fk):
    cfg = kis_token.load_config()
    clock = {"t": 1_000_000.0}
    sleeps = []
    first = kis_token.ensure_token(empty_db, cfg, clock=lambda: clock["t"], sleep=lambda s: (sleeps.append(s), clock.__setitem__("t", clock["t"] + s)))
    assert sleeps == []
    clock["t"] += 10
    again = kis_token.ensure_token(empty_db, cfg, invalid_token=first, clock=lambda: clock["t"],
                                   sleep=lambda s: (sleeps.append(s), clock.__setitem__("t", clock["t"] + s)))
    assert again != first and fk.token_n == 2
    assert len(sleeps) == 1 and 54 <= sleeps[0] <= 55.1        # 직전 발급 시도로부터 65초가 지나도록 대기


def test_renew_before_expiry_and_other_process_already_renewed(empty_db, env, fk):
    cfg = kis_token.load_config()
    clock = {"t": 1_000_000.0}
    t1 = kis_token.ensure_token(empty_db, cfg, clock=lambda: clock["t"], sleep=lambda s: None)
    clock["t"] += 86400 - 20 * 60                              # 만료 20분 전 → 30분 이내라 재발급
    t2 = kis_token.ensure_token(empty_db, cfg, clock=lambda: clock["t"], sleep=lambda s: clock.__setitem__("t", clock["t"] + s))
    assert t2 != t1 and fk.token_n == 2
    # 다른 프로세스가 이미 갱신했다면, 거부된 옛 토큰(invalid_token=t1)을 들고 와도 새 토큰을 그대로 쓴다
    assert kis_token.ensure_token(empty_db, cfg, invalid_token=t1, clock=lambda: clock["t"]) == t2 and fk.token_n == 2


def test_token_discarded_when_key_or_env_changes(empty_db, env, fk, monkeypatch):
    t1 = kis_token.ensure_token(empty_db, kis_token.load_config(), sleep=lambda s: None)
    monkeypatch.setenv("KIS_APP_KEY", "PSANOTHERKEY0000000000")
    t2 = kis_token.ensure_token(empty_db, kis_token.load_config(), sleep=lambda s: None)
    assert t2 != t1 and fk.token_n == 2


def test_config_validation(monkeypatch, env):
    monkeypatch.setenv("KIS_ENV", "paper")
    with pytest.raises(kis_token.KisConfigError):
        kis_token.load_config()
    monkeypatch.setenv("KIS_ENV", "mock")
    assert kis_token.load_config().base_url == "https://openapivts.koreainvestment.com:29443"
    monkeypatch.delenv("KIS_APP_KEY")
    assert kis_token.load_config() is None and not kis.is_configured()


# ------------------------------------------------------------------ 허용 목록
def test_trading_paths_and_unknown_trid_rejected_before_any_request(empty_db, env, fk):
    cfg = kis_token.load_config()
    for path, tr in (("/uapi/domestic-stock/v1/trading/order-cash", "TTTC0802U"),
                     (kis.DOMESTIC_PRICE, "TTTC0802U"),                                  # 허용 경로 + 다른 tr_id
                     ("/uapi/overseas-stock/v1/trading/order", "JTTT1002U")):
        with pytest.raises(http.HostNotAllowed):
            kis.get(empty_db, cfg, path, tr, {})
    assert fk.calls == [] and fk.token_n == 0                                           # 토큰조차 발급하지 않음


def test_host_https_redirect_rules(empty_db, env):
    cfg = kis_token.load_config()
    for url in ("http://openapi.koreainvestment.com:9443/x", "https://openapi.koreainvestment.com/x",
                "https://openapivts.koreainvestment.com:29443/x", "https://evil.example.com:9443/x",
                "https://openapi.koreainvestment.com.evil.com:9443/x", "https://u:p@openapi.koreainvestment.com:9443/x"):
        with pytest.raises(http.HostNotAllowed):
            http.validate_target("GET", url, cfg.hosts, kis._check)
    http.validate_target("GET", cfg.base_url + kis.DOMESTIC_PRICE, cfg.hosts, kis._check)
    with pytest.raises(http.HostNotAllowed):
        http.validate_target("POST", cfg.base_url + kis.DOMESTIC_PRICE, cfg.hosts, kis._check)
    assert kis_token.KisConfig("mock", "k", "s").hosts == frozenset({"openapivts.koreainvestment.com:29443"})


def test_token_reissued_once_on_expiry_then_gives_up(empty_db, env, fk, monkeypatch):
    monkeypatch.setattr(kis_token.time, "sleep", lambda s: None)
    cfg = kis_token.load_config()
    fk.prices["005930"] = "70000"
    kis.get(empty_db, cfg, kis.DOMESTIC_PRICE, "FHKST01010100", {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": "005930"})
    assert fk.token_n == 1
    fk.fail_with = [(500, {"msg_cd": "EGW00123"})]
    d = kis.get(empty_db, cfg, kis.DOMESTIC_PRICE, "FHKST01010100", {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": "005930"})
    assert d["rt_cd"] == "0" and fk.token_n == 2                                        # 재발급 1회 후 성공
    fk.fail_with = [(500, {"msg_cd": "EGW00123"}), (500, {"msg_cd": "EGW00123"})]
    with pytest.raises(http.HttpError):
        kis.get(empty_db, cfg, kis.DOMESTIC_PRICE, "FHKST01010100", {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": "005930"})
    assert fk.token_n == 3                                                              # 한 번의 호출에서 재발급은 1회


def test_rate_limit_signal_and_bucket_are_wired(monkeypatch, empty_db, env):
    seen = {}

    def fake(method, url, **kw):
        seen.update(kw)
        if url.endswith("tokenP"):
            return http.HttpResult({"access_token": "TOK-abcdefghijk", "expires_in": 86400}, 200, {})
        return http.HttpResult({"rt_cd": "0", "output": {"stck_prpr": "1"}}, 200, {})

    monkeypatch.setattr(http, "request_json", fake)
    kis.get(empty_db, kis_token.load_config(), kis.DOMESTIC_PRICE, "FHKST01010100", {})
    assert seen["bucket"] is ratelimit.KIS_REST_REAL and seen["bucket"].name == "kis_rest"
    assert seen["is_rate_limited"](500, {"msg_cd": "EGW00201"}) and not seen["is_rate_limited"](500, {"msg_cd": "X"})
    assert seen["headers"]["tr_id"] == "FHKST01010100"


# ------------------------------------------------------------------ 국내 provider
def test_kr_open_is_regular_observed_and_closed_is_close(empty_db, env, fk, monkeypatch):
    sid = _inst(empty_db, "kis_kr", "005930", "KR_STOCK", "KRW", "XKRX", "KR")
    _inst(empty_db, "kis_kr", "069500", "KR_ETF", "KRW", "XKRX", "KR")
    fk.prices.update({"005930": "70000", "069500": "35000"})
    now = dt("2026-12-18T02:00:00")                               # 금 11:00 KST 장중
    monkeypatch.setattr(kis, "_now", lambda: now)
    s = engine.collect(empty_db, "kis_kr", clock=lambda: now)
    assert s.ok == 2
    q = {r["source_id"]: r for r in store.latest_quotes(empty_db)}[sid]
    assert (q["session"], q["as_of_basis"], q["as_of"], q["price"]) == ("regular", "observed", None, "70000")
    now = dt("2026-12-18T06:45:00")                               # 15:45 KST 마감 후 → 종가
    fk.prices["005930"] = "70500"
    engine.collect(empty_db, "kis_kr", clock=lambda: now)
    rows = {(r["source_id"], r["session"]): r for r in store.latest_quotes(empty_db)}
    c = rows[(sid, "close")]
    assert c["price"] == "70500" and c["as_of_basis"] == "session_close" and c["as_of"].startswith("2026-12-18T06:30")
    assert rows[(sid, "regular")]["price"] == "70000"             # 종가가 장중 값을 덮지 않는다(행이 분리됨)


def test_kr_holiday_and_just_after_close(empty_db, env, fk, monkeypatch):
    sid = _inst(empty_db, "kis_kr", "005930", "KR_STOCK", "KRW", "XKRX", "KR")
    fk.prices["005930"] = "70000"
    monkeypatch.setattr(kis, "_now", lambda: dt("2026-12-18T06:32:00"))      # 15:32 — 확정 전
    s = engine.collect(empty_db, "kis_kr")
    assert s.skipped == "settling" and fk.calls == [] and store.health_rows(empty_db) == {}   # 시도가 아니므로 장애 집계 없음
    monkeypatch.setattr(kis, "_now", lambda: dt("2026-12-25T03:00:00"))      # 성탄절 휴장 → 직전 거래일(12/24) 종가
    engine.collect(empty_db, "kis_kr", clock=lambda: dt("2026-12-25T03:00:00"))
    q = store.latest_quotes(empty_db)[0]
    assert q["session"] == "close" and q["as_of"].startswith("2026-12-24T06:30")


def test_kr_failures_isolated_and_validated(empty_db, env, fk, monkeypatch):
    _inst(empty_db, "kis_kr", "005930", "KR_STOCK", "KRW", "XKRX", "KR")
    _inst(empty_db, "kis_kr", "000000", "KR_STOCK", "KRW", "XKRX", "KR")
    _inst(empty_db, "kis_kr", "111111", "KR_STOCK", "KRW", "XKRX", "KR")
    fk.prices.update({"005930": "70000", "000000": "0", "111111": "1,000"})
    monkeypatch.setattr(kis, "_now", lambda: dt("2026-12-18T02:00:00"))
    s = engine.collect(empty_db, "kis_kr", clock=lambda: dt("2026-12-18T02:00:00"))
    assert (s.ok, s.failed) == (1, 2)                                                 # 0원·쉼표 가격 거부


def test_run_cap(empty_db, env, fk, monkeypatch):
    monkeypatch.setattr(kis, "RUN_CAP", 2)
    for i in range(4):
        sym = f"00000{i}"
        _inst(empty_db, "kis_kr", sym, "KR_STOCK", "KRW", "XKRX", "KR")
        fk.prices[sym] = "100"
    monkeypatch.setattr(kis, "_now", lambda: dt("2026-12-18T02:00:00"))
    s = engine.collect(empty_db, "kis_kr", clock=lambda: dt("2026-12-18T02:00:00"))
    assert s.ok == 2 and sum(1 for c in fk.calls if c["path"].endswith("inquire-price")) == 2


# ------------------------------------------------------------------ 해외 provider
def test_overseas_regular_close_and_after_hours(empty_db, env, fk, monkeypatch):
    sid = _inst(empty_db, "kis_overseas", "AAPL", "US_STOCK", "USD", "XNAS", "US")
    _inst(empty_db, "kis_overseas", "SPY", "US_ETF", "USD", "ARCX", "US")
    fk.prices.update({"AAPL": "195.25", "SPY": "480.10"})
    now = dt("2026-12-18T16:00:00")                               # 11:00 ET 장중
    monkeypatch.setattr(kis, "_now", lambda: now)
    assert engine.collect(empty_db, "kis_overseas", clock=lambda: now).ok == 2
    assert {c["params"]["EXCD"] for c in fk.calls if c["path"].endswith("/price")} == {"NAS", "AMS"}   # MIC → EXCD
    now = dt("2026-12-18T21:20:00")                               # 16:20 ET (폐장 +20분) → 종가
    monkeypatch.setattr(kis, "_now", lambda: now)
    fk.prices["AAPL"] = "196.00"
    engine.collect(empty_db, "kis_overseas", clock=lambda: now)
    rows = {(r["source_id"], r["session"]): r for r in store.latest_quotes(empty_db)}
    c = rows[(sid, "close")]
    assert c["price"] == "196"
    assert c["as_of_basis"] == "session_close" and c["as_of"].startswith("2026-12-18T21:00")
    assert json.loads(c["extra_json"]) == {"prev_close": "190.10"}
    n = len(fk.calls)
    now = dt("2026-12-19T03:00:00")                               # 폐장 6시간 후 → 애프터마켓일 수 있어 저장하지 않음
    monkeypatch.setattr(kis, "_now", lambda: now)
    s = engine.collect(empty_db, "kis_overseas", clock=lambda: now)
    assert s.skipped == "closed" and len(fk.calls) == n
    assert {r["session"]: r["price"] for r in store.latest_quotes(empty_db, [sid])}["close"] == "196"   # 직전 종가 유지


def test_overseas_early_close_and_holiday(empty_db, env, fk, monkeypatch):
    _inst(empty_db, "kis_overseas", "AAPL", "US_STOCK", "USD", "XNAS", "US")
    fk.prices["AAPL"] = "190"
    now = dt("2026-12-24T18:20:00")                               # 12/24 조기폐장 13:00 ET(18:00Z) + 20분
    monkeypatch.setattr(kis, "_now", lambda: now)
    engine.collect(empty_db, "kis_overseas", clock=lambda: now)
    q = store.latest_quotes(empty_db)[0]
    assert q["session"] == "close" and q["as_of"].startswith("2026-12-24T18:00")
    now = dt("2026-12-25T20:00:00")                               # 휴장일 → close 윈도우 밖
    monkeypatch.setattr(kis, "_now", lambda: now)
    assert engine.collect(empty_db, "kis_overseas", clock=lambda: now).skipped == "closed"


def test_overseas_unsupported_exchange_is_error_not_crash(empty_db, env, fk, monkeypatch):
    _inst(empty_db, "kis_overseas", "7203", "US_STOCK", "JPY", "XNYS", "JP")
    _inst(empty_db, "kis_overseas", "NOEXCH", "US_STOCK", "USD", None, "US")            # 거래소 미지정 → EXCD 매핑 불가
    monkeypatch.setattr(kis, "_now", lambda: dt("2026-12-18T16:00:00"))
    fk.prices.update({"7203": "100", "NOEXCH": "10"})
    s = engine.collect(empty_db, "kis_overseas", clock=lambda: dt("2026-12-18T16:00:00"))
    assert (s.ok, s.failed) == (1, 1) and "거래소" in s.errors[0]                         # 한 종목 실패가 다른 종목을 막지 않음


# ------------------------------------------------------------------ 비밀값
def test_no_secrets_in_logs_errors_db_or_files(empty_db, env, fk, monkeypatch, caplog):
    sid = _inst(empty_db, "kis_kr", "005930", "KR_STOCK", "KRW", "XKRX", "KR")
    monkeypatch.setattr(kis, "_now", lambda: dt("2026-12-18T02:00:00"))
    fk.fail_with = [(400, {"msg_cd": "X"})]
    with caplog.at_level(logging.DEBUG):
        engine.collect(empty_db, "kis_kr", clock=lambda: dt("2026-12-18T02:00:00"))
        fk.prices["005930"] = "70000"
        engine.collect(empty_db, "kis_kr", clock=lambda: dt("2026-12-18T02:10:00"))
    blob = caplog.text + json.dumps(store.health_rows(empty_db), default=str) + json.dumps(store.latest_quotes(empty_db), default=str)
    for secret in (APPKEY, APPSECRET, "TOKEN-1-abcdefghijklmnop"):
        assert secret not in blob
        assert secret not in mask(f"failed with {secret}")
    for f in env.iterdir():
        assert APPKEY not in f.read_text() and APPSECRET not in f.read_text()


def test_providers_registered():
    assert {"kis_kr", "kis_overseas"} <= set(PROVIDERS)
