"""M1: 시세 엔진 기반 — 숫자 검증, 마이그레이션 안전성, 순서 보장 쓰기, 리미터, 달력, 마스킹, HTTP 가드"""
from __future__ import annotations

import hashlib
import logging
import sqlite3
import subprocess
import sys
import textwrap
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from backend.core import migrations
from backend.core.db import get_conn
from backend.market import calendars, http, ratelimit, store
from backend.market.models import (AsOfBasis, FetchResult, InvalidValue, PriceType, Quote, Session, SourceRef,
                                   format_decimal, parse_price, parse_rate, to_iso)
from backend.market.redact import get_logger, mask, register_secret

UTC = timezone.utc
REPO_ROOT = Path(__file__).resolve().parents[2]


def dt(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=UTC) if "+" not in s and not s.endswith("Z") else datetime.fromisoformat(s.replace("Z", "+00:00"))


# ================================================================ 숫자 검증 (8-4)
@pytest.mark.parametrize("bad", ["1e3", " 100", "100 ", "1,000", "NaN", "Infinity", "-1", "+1", "0", "0.0", "1.2.3", "",
                                 "0.12345678901", "99999999999999.5", "abc", True, False, 1.5, None, [], Decimal("NaN"),
                                 Decimal("Infinity"), Decimal("-5"), Decimal("1E+999999"), 0, -3, 10 ** 14])
def test_parse_price_rejects(bad):
    with pytest.raises(InvalidValue):
        parse_price(bad)


@pytest.mark.parametrize("good,expected", [("100", "100"), ("0.5", "0.5"), (Decimal("62865000.00000000"), "62865000"),
                                           (7, "7"), ("1345.05", "1345.05"), (Decimal("1E+3"), "1000"),
                                           ("0.0000000001", "0.0000000001")])
def test_parse_price_accepts(good, expected):
    assert format_decimal(parse_price(good)) == expected


def test_parse_rate_range():
    assert parse_rate("8.3285") == Decimal("8.3285")
    for bad in ("0.00001", "100001", "0"):
        with pytest.raises(InvalidValue):
            parse_rate(bad)


def test_quote_validation():
    t = dt("2026-12-18T00:00:00")
    ok = Quote(Decimal("100"), "KRW", PriceType.TRADE, Session.CLOSE, t, AsOfBasis.SESSION_CLOSE)
    assert ok.price == 100
    with pytest.raises(InvalidValue):   # observed에 as_of를 넣으면 추정 시각을 체결 시각처럼 쓰는 것
        Quote(Decimal("100"), "KRW", PriceType.TRADE, Session.REGULAR, t, AsOfBasis.OBSERVED)
    with pytest.raises(InvalidValue):   # source인데 as_of 없음
        Quote(Decimal("100"), "KRW", PriceType.TRADE, Session.REGULAR, None, AsOfBasis.SOURCE)
    with pytest.raises(InvalidValue):
        Quote(Decimal("100"), "krw", PriceType.TRADE, Session.CLOSE, t, AsOfBasis.SOURCE)
    with pytest.raises(InvalidValue):
        Quote(100.5, "KRW", PriceType.TRADE, Session.CLOSE, t, AsOfBasis.SOURCE)  # type: ignore[arg-type]
    with pytest.raises(InvalidValue):   # low > price
        Quote(Decimal("100"), "KRW", PriceType.TRADE, Session.NONE, t, AsOfBasis.SOURCE, low=Decimal("101"))


# ================================================================ 마이그레이션 (5-3)
def _tables(db: Path) -> set[str]:
    c = sqlite3.connect(db)
    try:
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        c.close()


def test_v20_applies_on_empty_db(empty_db):
    names = _tables(empty_db)
    for t in ("market_instruments", "market_sources", "market_quotes_latest", "market_quotes_daily",
              "market_source_health", "market_rate_limits", "market_usage_daily"):
        assert t in names
    c = sqlite3.connect(empty_db)
    assert c.execute("SELECT 1 FROM schema_migrations WHERE version = 20").fetchone()
    c.close()


def test_lower_numbered_migration_registered_after_v20_still_applies(tmp_path, monkeypatch):
    """v20이 이미 적용된 뒤 v10·v11이 새로 등록돼도 번호와 무관하게 적용된다 (모니터링 기능 병합 시나리오)"""
    monkeypatch.setattr(migrations, "MIGRATIONS", list(migrations.MIGRATIONS))
    db = tmp_path / "m.db"
    first = migrations.migrate(db)
    assert 20 in first

    ran = []
    migrations.register(10, "monitor core (test)", lambda c: (c.execute("CREATE TABLE monitor_t10 (id INTEGER)"), ran.append(10)))
    migrations.register(11, "monitor notify (test)", lambda c: (c.execute("CREATE TABLE monitor_t11 (id INTEGER)"), ran.append(11)))
    second = migrations.migrate(db)
    assert second == [10, 11] and ran == [10, 11]
    assert {"monitor_t10", "monitor_t11"} <= _tables(db)
    assert migrations.migrate(db) == []   # 재실행해도 아무것도 다시 적용되지 않음
    c = sqlite3.connect(db)
    assert c.execute("SELECT COUNT(*) FROM market_instruments").fetchone()[0] == 0
    c.close()


def test_register_detects_version_name_conflict(monkeypatch):
    monkeypatch.setattr(migrations, "MIGRATIONS", list(migrations.MIGRATIONS))
    with pytest.raises(ValueError, match="번호 충돌"):
        migrations.register(9, "monitor core", lambda c: None)       # 코어 v9와 이름이 다름 → 조용히 누락되지 않음
    with pytest.raises(ValueError):
        migrations.register(20, "something else", lambda c: None)
    migrations.register(9, "insights media_meta_json", lambda c: None)   # 같은 이름의 재등록은 무시
    migrations.register(20, "market core", lambda c: None)
    assert sum(1 for v, _, _ in migrations.MIGRATIONS if v == 9) == 1


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def test_migration_on_prod_copy_leaves_original_untouched(prod_copy_pristine, prod_copy_rw):
    original = REPO_ROOT / "data" / "test" / "insights.db"
    before = _sha(original)
    src = sqlite3.connect(f"file:{prod_copy_pristine}?mode=ro", uri=True)
    dst = sqlite3.connect(prod_copy_rw)
    for t in ("insights", "users", "stocks", "daily_prices", "wiki_claims"):
        assert src.execute(f"SELECT COUNT(*) FROM {t}").fetchone() == dst.execute(f"SELECT COUNT(*) FROM {t}").fetchone()
    assert dst.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert dst.execute("SELECT 1 FROM schema_migrations WHERE version = 20").fetchone()
    src.close(), dst.close()
    assert _sha(original) == before   # 운영 사본 원본은 바뀌지 않음


# ================================================================ 스키마 제약·트리거 (5-1)
@pytest.fixture()
def mdb(empty_db) -> Path:
    return empty_db


def _instrument(db, **kw):
    args = dict(asset_class="KR_STOCK", name="삼성전자", currency="KRW", exchange="XKRX", country="KR")
    args.update(kw)
    return store.create_instrument(db, **args)


def test_fk_triggers_reject_orphans_and_protect_parents(mdb):
    conn = sqlite3.connect(mdb, isolation_level=None)    # foreign_keys=OFF (레거시 호환 기본값) 그대로
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 0
    with pytest.raises(sqlite3.IntegrityError, match="부모"):
        conn.execute("INSERT INTO market_sources (instrument_id, provider, external_id) VALUES (999, 'upbit', 'KRW-BTC')")
    iid = _instrument(mdb)
    sid = store.add_source(mdb, iid, "kis_kr", "005930")
    with pytest.raises(sqlite3.IntegrityError, match="부모"):
        conn.execute("INSERT INTO market_source_health (source_id) VALUES (12345)")
    with pytest.raises(sqlite3.IntegrityError, match="삭제할 수 없습니다"):
        conn.execute("DELETE FROM market_instruments WHERE id = ?", (iid,))
    conn.execute("INSERT INTO market_source_health (source_id) VALUES (?)", (sid,))
    with pytest.raises(sqlite3.IntegrityError, match="삭제할 수 없습니다"):
        conn.execute("DELETE FROM market_sources WHERE id = ?", (sid,))
    conn.close()


def test_check_constraints(mdb):
    iid = _instrument(mdb)
    sid = store.add_source(mdb, iid, "upbit", "KRW-BTC")
    c = sqlite3.connect(mdb, isolation_level=None)
    base = "INSERT INTO market_quotes_latest (source_id, price_type, session, price, currency, as_of, as_of_basis, fetched_at) VALUES (?,?,?,?,?,?,?,?)"
    good = (sid, "trade", "continuous", "100", "KRW", "2026-12-20T00:00:00.000000Z", "source", "2026-12-20T00:00:01.000000Z")
    for bad_price in ("1e3", "NaN", "0", "0.0", "-1", "1.2.3", " 5", "", "9" * 30):
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(base, good[:3] + (bad_price,) + good[4:])
    with pytest.raises(sqlite3.IntegrityError):      # observed인데 as_of가 있음
        c.execute(base, good[:6] + ("observed", good[7]))
    with pytest.raises(sqlite3.IntegrityError):      # source인데 as_of 없음
        c.execute(base, good[:5] + (None, "source", good[7]))
    with pytest.raises(sqlite3.IntegrityError):
        c.execute(base, good[:1] + ("bogus",) + good[2:])
    c.execute(base, good)
    c.close()


def test_provider_not_hardcoded_in_schema(mdb):
    """새 공급원 이름은 스키마 변경 없이 등록 가능 (허용 여부는 애플리케이션이 PROVIDERS로 판정)"""
    iid = _instrument(mdb, asset_class="CARD_BOX", name="박스", currency="KRW", exchange=None, country=None)
    store.add_source(mdb, iid, "future_provider_x", "abc-1")
    with pytest.raises(InvalidValue):
        store.add_source(mdb, iid, "Bad-Name", "x")
    with pytest.raises(InvalidValue, match="이미 등록"):
        store.add_source(mdb, iid, "future_provider_x", "abc-1")


def test_unknown_exchange_requires_calendar(mdb):
    with pytest.raises(ValueError, match="calendars.EXCHANGES"):
        _instrument(mdb, exchange="XTKS", country="JP", currency="JPY")


def test_query_plans_use_indexes(mdb):
    iid = _instrument(mdb)
    store.add_source(mdb, iid, "kis_kr", "005930")
    c = sqlite3.connect(mdb, isolation_level=None)

    def plan(sql, *p):
        return " ".join(r[3] for r in c.execute("EXPLAIN QUERY PLAN " + sql, p))

    assert "ix_market_sources_collect" in plan("SELECT * FROM market_sources WHERE provider = ? AND active = 1", "kis_kr")
    assert "ix_market_sources_instrument" in plan("SELECT * FROM market_sources WHERE instrument_id = ?", 1)
    assert "USING INDEX" in plan("SELECT * FROM market_quotes_daily WHERE source_id = ? AND price_type = ? AND date >= ?", 1, "trade", "2026-01-01")
    assert "USING" in plan("SELECT * FROM market_quotes_latest WHERE source_id = ?", 1)
    c.close()


# ================================================================ 순서 보장 쓰기 (5-2)
def _ref(mdb, provider="upbit", ext="KRW-BTC", mic=None, cur="KRW") -> SourceRef:
    iid = _instrument(mdb, asset_class="CRYPTO", name=ext, currency=cur, exchange=mic, country=None)
    sid = store.add_source(mdb, iid, provider, ext)
    return store.get_source(mdb, sid)


def _q(price, as_of, basis=AsOfBasis.SOURCE, session=Session.CONTINUOUS, ptype=PriceType.TRADE):
    return Quote(Decimal(price), "KRW", ptype, session, dt(as_of) if as_of else None, basis)


def _latest(mdb, sid):
    return {(r["price_type"], r["session"]): r for r in store.latest_quotes(mdb, [sid])}


def test_late_old_result_does_not_overwrite_newer(mdb):
    ref = _ref(mdb)
    t1, t2 = dt("2026-12-20T10:00:00"), dt("2026-12-20T10:10:00")
    store.record_result(mdb, FetchResult(ref, (_q("200", "2026-12-20T10:10:00"),)), fetched_at=t2)
    n = store.record_result(mdb, FetchResult(ref, (_q("100", "2026-12-20T10:00:00"),)), fetched_at=t1)  # 늦게 도착한 옛 요청
    assert n == 0
    assert _latest(mdb, ref.source_id)[("trade", "continuous")]["price"] == "200"


def test_cached_old_source_timestamp_does_not_overwrite(mdb):
    """원천이 캐시된 옛 값(as_of가 더 과거)을 돌려줘도 최신 시세를 덮지 않는다"""
    ref = _ref(mdb)
    store.record_result(mdb, FetchResult(ref, (_q("200", "2026-12-20T10:10:00"),)), fetched_at=dt("2026-12-20T10:11:00"))
    n = store.record_result(mdb, FetchResult(ref, (_q("100", "2026-12-20T10:00:00"),)), fetched_at=dt("2026-12-20T10:12:00"))
    assert n == 0 and _latest(mdb, ref.source_id)[("trade", "continuous")]["price"] == "200"


def test_observed_basis_never_compared_with_source_time(mdb):
    ref = _ref(mdb, "kis_kr", "005930", "XKRX")
    q_obs = _q("100", None, AsOfBasis.OBSERVED, Session.REGULAR)
    store.record_result(mdb, FetchResult(ref, (q_obs,)), fetched_at=dt("2026-12-18T01:00:00"))
    q_obs2 = _q("101", None, AsOfBasis.OBSERVED, Session.REGULAR)
    assert store.record_result(mdb, FetchResult(ref, (q_obs2,)), fetched_at=dt("2026-12-18T01:10:00")) == 1
    row = _latest(mdb, ref.source_id)[("trade", "regular")]
    assert row["price"] == "101" and row["as_of"] is None and row["as_of_basis"] == "observed"


def test_close_and_regular_are_separate_rows_and_daily_prefers_close(mdb):
    ref = _ref(mdb, "kis_kr", "005930", "XKRX")
    close = Quote(Decimal("70000"), "KRW", PriceType.TRADE, Session.CLOSE, dt("2026-12-18T06:30:00"), AsOfBasis.SESSION_CLOSE)
    store.record_result(mdb, FetchResult(ref, (close,)), fetched_at=dt("2026-12-18T06:40:00"))
    reg = _q("69000", None, AsOfBasis.OBSERVED, Session.REGULAR)
    store.record_result(mdb, FetchResult(ref, (reg,)), fetched_at=dt("2026-12-18T06:45:00"))   # 종가 이후 늦은 장중값
    rows = _latest(mdb, ref.source_id)
    assert rows[("trade", "close")]["price"] == "70000" and rows[("trade", "regular")]["price"] == "69000"
    daily = store.history(mdb, ref.source_id, "trade", days=3650)
    assert [(d["date"], d["price"], d["session"]) for d in daily] == [("2026-12-18", "70000", "close")]   # KST 세션일


def test_failure_keeps_last_good_and_skip_is_not_an_attempt(mdb):
    ref = _ref(mdb)
    store.record_result(mdb, FetchResult(ref, (_q("200", "2026-12-20T10:00:00"),)), fetched_at=dt("2026-12-20T10:00:01"))
    store.record_result(mdb, FetchResult(ref, error="HTTP 500 appkey=SECRETVALUE123"), fetched_at=dt("2026-12-20T10:10:00"))
    store.record_result(mdb, FetchResult(ref, error="timeout"), fetched_at=dt("2026-12-20T10:20:00"))
    store.record_result(mdb, FetchResult(ref, skipped="holiday"), fetched_at=dt("2026-12-20T10:30:00"))
    h = store.health_rows(mdb)[ref.source_id]
    assert h["fail_streak"] == 2 and h["last_error"] == "timeout" and h["last_success_at"].startswith("2026-12-20T10:00:01")
    assert _latest(mdb, ref.source_id)[("trade", "continuous")]["price"] == "200"    # 직전 정상값 유지
    store.record_result(mdb, FetchResult(ref, (_q("210", "2026-12-20T10:40:00"),)), fetched_at=dt("2026-12-20T10:40:01"))
    assert store.health_rows(mdb)[ref.source_id]["fail_streak"] == 0
    # 늦게 도착한 옛 실패가 최신 성공 상태를 되돌리지 못함
    store.record_result(mdb, FetchResult(ref, error="old failure"), fetched_at=dt("2026-12-20T10:15:00"))
    assert store.health_rows(mdb)[ref.source_id]["fail_streak"] == 0


def test_error_text_is_masked_in_db(mdb, monkeypatch):
    monkeypatch.setenv("KIS_APP_SECRET", "SUPERSECRETVALUE")
    ref = _ref(mdb)
    store.record_result(mdb, FetchResult(ref, error="fail SUPERSECRETVALUE and Bearer abc.def.ghi"), fetched_at=dt("2026-12-20T10:00:00"))
    err = store.health_rows(mdb)[ref.source_id]["last_error"]
    assert "SUPERSECRETVALUE" not in err and "abc.def.ghi" not in err


def test_guard_blocks_write_when_lease_lost(mdb):
    ref = _ref(mdb)

    class Lost(Exception):
        pass

    def guard(conn):
        raise Lost()

    with pytest.raises(Lost):
        store.record_result(mdb, FetchResult(ref, (_q("200", "2026-12-20T10:00:00"),)), fetched_at=dt("2026-12-20T10:00:01"), guard=guard)
    assert store.latest_quotes(mdb, [ref.source_id]) == []     # 롤백되어 아무것도 남지 않음


def test_fx_asof_lookup(mdb):
    iid = store.create_instrument(mdb, asset_class="FX", name="USD/KRW", currency="KRW")
    sid = store.add_source(mdb, iid, "frankfurter", "USD/KRW")
    ref = store.get_source(mdb, sid)
    for d, p in (("2026-12-17", "1340"), ("2026-12-18", "1345.05")):
        q = Quote(Decimal(p), "KRW", PriceType.REFERENCE, Session.NONE, dt(f"{d}T15:00:00"), AsOfBasis.SESSION_CLOSE)
        store.record_result(mdb, FetchResult(ref, (q,)), fetched_at=dt(f"{d}T16:00:00"))
    assert store.fx_rate_on(mdb, sid, "2026-12-20")["date"] == "2026-12-18"     # 토요일 → 직전 영업일 기준환율
    assert store.fx_rate_on(mdb, sid, "2026-12-17")["price"] == "1340"
    assert store.fx_rate_on(mdb, sid, "2026-12-01") is None


# ================================================================ 리미터 (6-2)
class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


def test_acquire_spaces_requests(mdb):
    clk, b = FakeClock(), ratelimit.Bucket("t1", 1.0)
    times = [ratelimit.acquire(mdb, b, clock=clk.now, sleep=clk.sleep) for _ in range(4)]
    assert all(times[i + 1] - times[i] >= 1.0 for i in range(3))


def test_penalty_is_shared_and_respected(mdb):
    clk, b = FakeClock(), ratelimit.Bucket("t2", 0.1)
    ratelimit.acquire(mdb, b, clock=clk.now, sleep=clk.sleep)
    ratelimit.penalize(mdb, "t2", 5.0, clock=clk.now)      # 다른 프로세스가 429를 받은 상황
    t = ratelimit.acquire(mdb, b, clock=clk.now, sleep=clk.sleep)
    assert t >= 1000.0 + 5.0


def test_caps_daily_and_monthly_and_retries_count(mdb):
    clk = FakeClock()
    d = ratelimit.Bucket("t3", 0.0, 2)
    ratelimit.acquire(mdb, d, clock=clk.now), ratelimit.acquire(mdb, d, clock=clk.now)
    with pytest.raises(ratelimit.QuotaExceeded):
        ratelimit.acquire(mdb, d, clock=clk.now)
    m = ratelimit.Bucket("t4", 0.0, 1, "month")
    ratelimit.acquire(mdb, m, clock=clk.now)
    with pytest.raises(ratelimit.QuotaExceeded):
        ratelimit.acquire(mdb, m, clock=clk.now)
    assert ratelimit.usage(mdb, "t3", ratelimit.period_key(clk.t, "day")) == 2


def test_wait_too_long(mdb):
    clk = FakeClock()
    ratelimit.penalize(mdb, "t5", 500.0, clock=clk.now)
    with pytest.raises(ratelimit.WaitTooLong):
        ratelimit.acquire(mdb, ratelimit.Bucket("t5", 0.1), clock=clk.now, sleep=clk.sleep, max_wait=30)


def test_limiter_shared_across_processes(mdb):
    """프로세스 2개가 같은 버킷에서 번갈아 획득해도 전체 간격이 유지된다"""
    script = textwrap.dedent("""
        import sys, time
        from pathlib import Path
        from backend.market import ratelimit
        db = Path(sys.argv[1]); b = ratelimit.Bucket("mp", 0.1)
        for _ in range(5):
            print(f"{ratelimit.acquire(db, b):.4f}", flush=True)
    """)
    procs = [subprocess.Popen([sys.executable, "-c", script, str(mdb)], cwd=REPO_ROOT, stdout=subprocess.PIPE, text=True)
             for _ in range(2)]
    stamps = sorted(float(x) for p in procs for x in p.communicate(timeout=60)[0].split())
    assert len(stamps) == 10
    gaps = [b - a for a, b in zip(stamps, stamps[1:])]
    assert min(gaps) >= 0.1 - 0.005, f"최소 간격 위반: {min(gaps):.4f}"


# ================================================================ HTTP 가드·마스킹 (9)
class FakeResp:
    def __init__(self, status=200, body="{}", headers=None):
        self.status_code, self.text, self.headers = status, body, headers or {}


class FakeSession:
    def __init__(self, *resps):
        self.resps, self.calls = list(resps), []

    def request(self, method, url, **kw):
        self.calls.append((method, url, kw))
        r = self.resps.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


HOSTS = frozenset({"api.example.com:443"})


def _call(mdb, sess, **kw):
    clk = FakeClock()
    return http.request_json("GET", "https://api.example.com/v1/x", db=mdb, hosts=HOSTS, session=sess,
                             clock=clk.now, sleep=clk.sleep, **kw)


def test_http_blocks_bad_targets_before_any_request(mdb):
    sess = FakeSession()
    for url in ("http://api.example.com/x", "https://evil.example.com/x", "https://api.example.com:8443/x",
                "https://user:pw@api.example.com/x", "https://api.example.com.evil.com/x"):
        with pytest.raises(http.HostNotAllowed):
            http.request_json("GET", url, db=mdb, hosts=HOSTS, session=sess)
    assert sess.calls == []


def test_http_no_redirect_follow_and_flags(mdb):
    sess = FakeSession(FakeResp(302, "", {"Location": "https://evil.example.com/"}))
    with pytest.raises(http.HttpError, match="리다이렉트"):
        _call(mdb, sess)
    kw = sess.calls[0][2]
    assert kw["allow_redirects"] is False and kw["verify"] is True
    assert http._session().trust_env is False


def test_http_decimal_json_and_retries_count_usage(mdb):
    b = ratelimit.Bucket("h1", 0.1, 100)
    sess = FakeSession(FakeResp(503), FakeResp(200, '{"p": 62865000.00000000}'))
    res = _call(mdb, sess, bucket=b)
    assert isinstance(res.data["p"], Decimal) and len(sess.calls) == 2
    assert ratelimit.usage(mdb, "h1", ratelimit.period_key(1000.0, "day")) == 2   # 재시도도 사용량에 포함


def test_http_429_sets_shared_penalty_then_retries(mdb):
    b = ratelimit.Bucket("h2", 0.1)
    sess = FakeSession(FakeResp(429, "{}", {"Retry-After": "3"}), FakeResp(200, "{}"))
    clk = FakeClock()
    http.request_json("GET", "https://api.example.com/v1/x", db=mdb, hosts=HOSTS, session=sess, bucket=b,
                      clock=clk.now, sleep=clk.sleep)
    assert len(sess.calls) == 2 and clk.t >= 1003.0      # 벌칙 3초 뒤에 재시도


def test_http_provider_specific_rate_limit_signal(mdb):
    b = ratelimit.Bucket("h3", 0.1)
    limited = FakeResp(500, '{"msg_cd": "EGW00201"}')
    sess = FakeSession(limited, FakeResp(200, "{}"))
    clk = FakeClock()
    http.request_json("GET", "https://api.example.com/v1/x", db=mdb, hosts=HOSTS, session=sess, bucket=b,
                      is_rate_limited=lambda s, d: isinstance(d, dict) and d.get("msg_cd") == "EGW00201",
                      clock=clk.now, sleep=clk.sleep)
    assert len(sess.calls) == 2


def test_http_gives_up_after_retries_and_4xx_not_retried(mdb):
    with pytest.raises(http.HttpError):
        _call(mdb, FakeSession(FakeResp(500), FakeResp(500), FakeResp(500)))
    s = FakeSession(FakeResp(404, '{"msg_cd": "X1"}'))
    with pytest.raises(http.HttpError) as ei:
        _call(mdb, s)
    assert len(s.calls) == 1 and ei.value.code == "X1"


def test_mask_and_logger_filter(monkeypatch, caplog):
    monkeypatch.setenv("KIS_APP_KEY", "PSAbcdefgh123456")
    register_secret("tok-runtime-1234567890")
    text = "key=PSAbcdefgh123456 Authorization: Bearer tok-runtime-1234567890 appsecret=xyz987654 access_token: qwerty123456"
    out = mask(text)
    for leaked in ("PSAbcdefgh123456", "tok-runtime-1234567890", "xyz987654", "qwerty123456"):
        assert leaked not in out
    log = get_logger("backend.market.test_mask")
    with caplog.at_level(logging.INFO, logger="backend.market.test_mask"):
        log.warning("call failed token=%s", "tok-runtime-1234567890")
    assert "tok-runtime-1234567890" not in caplog.text
    err = http.HttpError("failed with PSAbcdefgh123456")
    assert "PSAbcdefgh123456" not in str(err)


# ================================================================ 달력·세션·stale (8)
def test_holidays_and_early_close():
    assert not calendars.is_trading_day("KRX", date(2026, 12, 25))
    assert not calendars.is_trading_day("KRX", date(2026, 12, 31))          # 연말 휴장
    assert not calendars.is_trading_day("KRX", date(2026, 7, 17))
    assert calendars.is_trading_day("KRX", date(2026, 9, 28))               # 추석 대체휴일 없음(공식 목록)
    assert not calendars.is_trading_day("NYSE", date(2026, 7, 3))
    assert calendars.is_trading_day("NYSE", date(2026, 12, 24))
    assert calendars.close_time("XNYS", date(2026, 12, 24)).hour == 13       # 조기폐장
    assert calendars.close_time("XNYS", date(2026, 12, 23)).hour == 16
    assert not calendars.is_trading_day("NYSE", date(2026, 12, 19))          # 토요일


def test_target_days_and_easter():
    assert calendars.easter(2027) == date(2027, 3, 28) and calendars.easter(2026) == date(2026, 4, 5)
    assert not calendars.is_target_day(date(2027, 3, 26)) and not calendars.is_target_day(date(2027, 3, 29))
    assert not calendars.is_target_day(date(2026, 12, 25)) and not calendars.is_target_day(date(2026, 12, 26))
    assert calendars.is_target_day(date(2026, 12, 24))
    assert calendars.previous_target_day(date(2026, 12, 21)) == date(2026, 12, 18)


def test_market_state_and_dst():
    assert calendars.market_state("XKRX", dt("2026-12-18T00:30:00")) == "open"          # 09:30 KST
    assert calendars.market_state("XKRX", dt("2026-12-18T06:31:00")) == "closed"        # 15:31 KST
    assert calendars.market_state("XNYS", dt("2026-12-18T15:00:00")) == "open"          # 10:00 EST
    assert calendars.market_state("XNYS", dt("2026-07-01T13:45:00")) == "open"          # 09:45 EDT (서머타임)
    assert calendars.market_state("XNYS", dt("2026-07-01T14:20:00")) == "open"
    assert calendars.market_state("XNYS", dt("2026-07-03T15:00:00")) == "closed"        # 휴장일
    assert calendars.last_closed_session("XKRX", dt("2026-12-21T00:10:00")) == date(2026, 12, 18)   # 월요일 개장 직후 → 금요일


def test_expected_runs_skip_holidays_and_offhours():
    sat_to_mon = calendars.expected_runs("kis_kr", dt("2026-12-19T00:00:00"), dt("2026-12-20T23:59:00"))
    assert sat_to_mon == []                                                      # 주말에는 예정 실행이 없다
    day = calendars.expected_runs("kis_kr", dt("2026-12-17T15:00:00"), dt("2026-12-18T15:00:00"))
    assert len(day) == 39 + 1 and day[0] == dt("2026-12-18T00:00:00") and day[-1] == dt("2026-12-18T06:40:00")
    assert calendars.expected_runs("kis_kr", dt("2026-12-24T15:00:00"), dt("2026-12-25T15:00:00")) == []   # 12/25 휴장
    early = calendars.expected_runs("kis_overseas", dt("2026-12-24T00:00:00"), dt("2026-12-25T00:00:00"))
    assert early[-1] == dt("2026-12-24T18:15:00") and len(early) == 7 + 1       # 조기폐장: 09:30~12:30 + 13:15 (ET=UTC-5)
    assert len(calendars.expected_runs("upbit", dt("2026-12-20T00:00:00"), dt("2026-12-20T01:00:00"))) == 6
    fx = calendars.expected_runs("frankfurter", dt("2026-12-18T00:00:00"), dt("2026-12-21T00:00:00"))
    assert [s.hour for s in fx] == [15, 17]                                      # 금요일만 (16:30·18:00 CET)


def test_collect_failing_ignores_holidays_and_offhours():
    sat = dt("2026-12-19T12:00:00")
    fri_close = dt("2026-12-18T06:41:00")
    created = dt("2026-12-01T00:00:00")
    assert not calendars.collect_failing("kis_kr", last_success_at=fri_close, created_at=created, fail_streak=0, now=sat)
    assert not calendars.collect_failing("kis_kr", last_success_at=fri_close, created_at=created, fail_streak=0,
                                         now=dt("2026-12-20T20:00:00"))                 # 일요일 밤
    # 장중에 슬롯 3개 연속 성공이 없으면 장애
    assert calendars.collect_failing("kis_kr", last_success_at=dt("2026-12-18T00:00:00"), created_at=created,
                                     fail_streak=0, now=dt("2026-12-18T01:00:00"))
    assert calendars.collect_failing("kis_kr", last_success_at=fri_close, created_at=created, fail_streak=3, now=sat)
    assert calendars.collect_failing("upbit", last_success_at=None, created_at=created, fail_streak=0, now=sat)
    assert not calendars.collect_failing("upbit", last_success_at=None, created_at=dt("2026-12-19T11:55:00"),
                                         fail_streak=0, now=sat)   # 방금 등록된 source는 아직 장애가 아님


def _fresh(provider, now, *, session="close", as_of=None, basis="session_close", fetched=None, mic=None, meta=None):
    return calendars.freshness(provider=provider, exchange_mic=mic, session=session, as_of=as_of, as_of_basis=basis,
                               fetched_at=fetched or now, now=now, meta=meta)


def test_freshness_kis_kr():
    close_fri = dt("2026-12-18T06:30:00")
    # 주말: 금요일 종가면 정상
    assert not _fresh("kis_kr", dt("2026-12-19T12:00:00"), as_of=close_fri).stale
    # 월요일 장 시작 전: 금요일 종가면 정상, 장중(regular) 값만 있으면 stale
    assert not _fresh("kis_kr", dt("2026-12-20T23:00:00"), as_of=close_fri).stale
    assert _fresh("kis_kr", dt("2026-12-20T23:00:00"), session="regular", as_of=None, basis="observed",
                  fetched=dt("2026-12-18T06:20:00")).stale
    # 장중: 30분 이내는 정상, 초과는 stale (observed는 수집 시각 기준)
    now = dt("2026-12-18T02:00:00")
    assert not _fresh("kis_kr", now, session="regular", as_of=None, basis="observed", fetched=dt("2026-12-18T01:45:00")).stale
    assert _fresh("kis_kr", now, session="regular", as_of=None, basis="observed", fetched=dt("2026-12-18T01:15:00")).stale
    # 마감 직후 유예: 15:35에는 종가 실행 전이어도 장중 값이 최근이면 정상
    assert not _fresh("kis_kr", dt("2026-12-18T06:35:00"), session="regular", as_of=None, basis="observed",
                      fetched=dt("2026-12-18T06:25:00")).stale
    # 휴장일(12/25) 다음 날 아침: 직전 거래일(12/24) 종가면 정상
    assert not _fresh("kis_kr", dt("2026-12-26T01:00:00"), as_of=dt("2026-12-24T06:30:00")).stale


def test_freshness_overseas_upbit_fx_cardmochi_manual():
    # 미국: 금요일 종가(16:00 EST = 21:00Z)는 주말 내내 정상, 목요일 종가는 stale
    assert not _fresh("kis_overseas", dt("2026-12-20T12:00:00"), as_of=dt("2026-12-18T21:00:00")).stale
    assert _fresh("kis_overseas", dt("2026-12-20T12:00:00"), as_of=dt("2026-12-17T21:00:00")).stale
    # 업비트
    now = dt("2026-12-20T12:00:00")
    assert not _fresh("upbit", now, session="continuous", as_of=dt("2026-12-20T11:40:00"), basis="source").stale
    assert _fresh("upbit", now, session="continuous", as_of=dt("2026-12-20T11:00:00"), basis="source").stale
    # 환율: 일요일에 금요일(12-18) 기준일은 정상 / 12-16 기준일은 stale
    assert not _fresh("frankfurter", now, session="none", as_of=dt("2026-12-18T15:00:00")).stale
    assert _fresh("frankfurter", now, session="none", as_of=dt("2026-12-16T15:00:00")).stale
    # 카드·수동
    assert not _fresh("cardmochi", now, session="none", as_of=dt("2026-12-10T00:00:00"), basis="source").stale
    assert _fresh("cardmochi", now, session="none", as_of=dt("2026-12-01T00:00:00"), basis="source").stale
    assert _fresh("manual", now, session="none", as_of=dt("2026-12-01T00:00:00"), basis="source").stale
    assert not _fresh("manual", now, session="none", as_of=dt("2026-12-01T00:00:00"), basis="source", meta={"stale_days": 30}).stale


def test_snapshot_dates():
    d = calendars.snapshot_date
    assert d("kis_kr", exchange_mic="XKRX", session="close", as_of=dt("2026-12-18T06:30:00"), fetched_at=dt("2026-12-18T06:40:00")) == date(2026, 12, 18)
    assert d("kis_overseas", exchange_mic="XNYS", session="close", as_of=dt("2026-12-19T01:00:00"), fetched_at=dt("2026-12-19T01:10:00")) == date(2026, 12, 18)   # 현지(ET) 세션일
    assert d("upbit", exchange_mic=None, session="continuous", as_of=dt("2026-12-19T15:30:00"), fetched_at=dt("2026-12-19T15:31:00")) == date(2026, 12, 20)    # KST 달력일
    assert d("frankfurter", exchange_mic=None, session="none", as_of=dt("2026-12-18T15:00:00"), fetched_at=dt("2026-12-20T00:00:00")) == date(2026, 12, 18)  # 수집일이 아닌 기준일


def test_calendar_warning_when_coverage_ends(monkeypatch):
    assert calendars.calendar_warnings(dt("2026-12-20T00:00:00")) == []
    assert any("KRX" in w for w in calendars.calendar_warnings(dt("2027-12-10T00:00:00")))
