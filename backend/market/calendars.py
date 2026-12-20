"""
거래소 달력·세션·수집 일정·stale 판정 (신규 의존성 없음 — zoneinfo + 정적 휴장일 목록)

휴장일 출처 (2026-12-20 확인, 연 1회 공식 공지와 대조해 갱신할 것)
- KRX: https://global.krx.co.kr/contents/GLB/05/0501/0501110000/GLB0501110000.jsp (Market Closing(Holiday), 2026·2027)
- NYSE: https://www.nyse.com/trade/hours-calendars (2026·2027 휴장일, 조기폐장 13:00 ET)
- ECB TARGET 영업일: 주말, 1/1, 성금요일, 부활절 월요일, 5/1, 12/25, 12/26 (계산식)
KRX 정규장 시간(09:00–15:30)은 공식 페이지로 확인하지 못한 값입니다 (live 검증·공지 확인 항목).

확장: 새 시장(일본·홍콩 등)은 EXCHANGES·HOLIDAYS·COVERAGE에 행을 추가하면 됩니다.

원칙: 휴장·장외·야간의 수집 중단은 장애가 아닙니다. collect_failing은 '예정된 실행 슬롯'만 셉니다.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
KST = ZoneInfo("Asia/Seoul")
NY = ZoneInfo("America/New_York")
BERLIN = ZoneInfo("Europe/Berlin")
JST = ZoneInfo("Asia/Tokyo")


@dataclass(frozen=True)
class Exchange:
    mic: str
    calendar: str      # HOLIDAYS 키
    tz: ZoneInfo
    open: time
    close: time


EXCHANGES: dict[str, Exchange] = {
    "XKRX": Exchange("XKRX", "KRX", KST, time(9, 0), time(15, 30)),
    "XNAS": Exchange("XNAS", "NYSE", NY, time(9, 30), time(16, 0)),
    "XNYS": Exchange("XNYS", "NYSE", NY, time(9, 30), time(16, 0)),
    "ARCX": Exchange("ARCX", "NYSE", NY, time(9, 30), time(16, 0)),
}


def _dates(s: str) -> frozenset[date]:
    return frozenset(date.fromisoformat(x) for x in s.split())


HOLIDAYS: dict[str, frozenset[date]] = {
    "KRX": _dates("""
        2026-01-01 2026-02-16 2026-02-17 2026-02-18 2026-03-02 2026-05-01 2026-05-05 2026-05-25 2026-06-03
        2026-07-17 2026-08-17 2026-09-24 2026-09-25 2026-10-05 2026-10-09 2026-12-25 2026-12-31
        2027-01-01 2027-02-08 2027-02-09 2027-03-01 2027-05-03 2027-05-05 2027-05-13 2027-07-19 2027-08-16
        2027-09-14 2027-09-15 2027-09-16 2027-10-04 2027-10-11 2027-12-27 2027-12-31"""),
    "NYSE": _dates("""
        2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 2026-06-19 2026-07-03 2026-09-07 2026-11-26 2026-12-25
        2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24"""),
}
EARLY_CLOSE: dict[str, dict[date, time]] = {
    "NYSE": {date(2026, 11, 27): time(13, 0), date(2026, 12, 24): time(13, 0), date(2027, 11, 26): time(13, 0)},
}
COVERAGE: dict[str, tuple[date, date]] = {
    "KRX": (date(2026, 1, 1), date(2027, 12, 31)),
    "NYSE": (date(2026, 1, 1), date(2027, 12, 31)),
}


def exchange(mic: str) -> Exchange:
    try:
        return EXCHANGES[mic]
    except KeyError:
        raise ValueError(f"지원하지 않는 거래소: {mic} (calendars.EXCHANGES에 추가 필요)") from None


def in_coverage(cal: str, d: date) -> bool:
    s, e = COVERAGE[cal]
    return s <= d <= e


def calendar_warnings(now: datetime, horizon_days: int = 30) -> list[str]:
    """휴장일 목록이 곧 끝나거나 이미 지난 달력 (/status에 노출)"""
    today = now.astimezone(UTC).date()
    return [f"calendar_out_of_range:{cal}(~{e.isoformat()})" for cal, (_, e) in COVERAGE.items()
            if today > e - timedelta(days=horizon_days)]


# ---------------------------------------------------------------- 거래일·세션
def is_trading_day(cal: str, d: date) -> bool:
    return d.weekday() < 5 and d not in HOLIDAYS.get(cal, frozenset())


def close_time(mic: str, d: date) -> time:
    ex = exchange(mic)
    return EARLY_CLOSE.get(ex.calendar, {}).get(d, ex.close)


def _at(ex: Exchange, d: date, t: time) -> datetime:
    return datetime.combine(d, t, tzinfo=ex.tz).astimezone(UTC)


def open_dt(mic: str, d: date) -> datetime:
    ex = exchange(mic)
    return _at(ex, d, ex.open)


def close_dt(mic: str, d: date) -> datetime:
    return _at(exchange(mic), d, close_time(mic, d))


def market_state(mic: str, now: datetime) -> str:
    """'open' | 'closed' (주말·휴장·장외 모두 closed)"""
    ex = exchange(mic)
    d = now.astimezone(ex.tz).date()
    if is_trading_day(ex.calendar, d) and open_dt(mic, d) <= now < close_dt(mic, d):
        return "open"
    return "closed"


def last_closed_session(mic: str, now: datetime) -> date:
    """마감이 지난 가장 최근 세션일"""
    ex = exchange(mic)
    d = now.astimezone(ex.tz).date()
    for _ in range(20):
        if is_trading_day(ex.calendar, d) and close_dt(mic, d) <= now:
            return d
        d -= timedelta(days=1)
    raise RuntimeError("최근 거래일을 찾지 못했습니다")


def local_date(mic: str, dt: datetime) -> date:
    return dt.astimezone(exchange(mic).tz).date()


# ---------------------------------------------------------------- ECB TARGET (환율 영업일)
def easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def is_target_day(d: date) -> bool:
    if d.weekday() >= 5:
        return False
    if (d.month, d.day) in ((1, 1), (5, 1), (12, 25), (12, 26)):
        return False
    e = easter(d.year)
    return d not in (e - timedelta(days=2), e + timedelta(days=1))


def previous_target_day(d: date) -> date:
    d -= timedelta(days=1)
    while not is_target_day(d):
        d -= timedelta(days=1)
    return d


# ---------------------------------------------------------------- 수집 일정 (Worker 스케줄과 같은 규칙)
def _hm_range(h0: int, m0: int, h1: int, m1: int, step: int) -> list[time]:
    out, cur, end = [], h0 * 60 + m0, h1 * 60 + m1
    while cur <= end:
        out.append(time(cur // 60, cur % 60))
        cur += step
    return out


def _day_slots(provider: str, d: date) -> list[datetime]:
    """provider 현지 날짜 d의 예정 실행 시각 (UTC)"""
    if provider == "kis_kr":
        ex = exchange("XKRX")
        if not is_trading_day(ex.calendar, d):
            return []
        times = _hm_range(9, 0, 15, 20, 10) + [time(15, 40)]
        return [_at(ex, d, t) for t in times]
    if provider == "kis_overseas":
        ex = exchange("XNYS")
        if not is_trading_day(ex.calendar, d):
            return []
        close = close_time("XNYS", d)
        last_tick = (datetime.combine(d, close) - timedelta(minutes=30)).time()
        ticks = [t for t in _hm_range(9, 30, 23, 30, 30) if t <= last_tick]
        closing = (datetime.combine(d, close) + timedelta(minutes=15)).time()
        return [_at(ex, d, t) for t in ticks + [closing]]
    if provider == "frankfurter":
        if not is_target_day(d):
            return []
        return [datetime.combine(d, t, tzinfo=BERLIN).astimezone(UTC) for t in (time(16, 30), time(18, 0))]
    if provider == "cardmochi":
        return [datetime.combine(d, time(10, 0), tzinfo=JST).astimezone(UTC)]
    return []


_PROVIDER_TZ = {"kis_kr": KST, "kis_overseas": NY, "frankfurter": BERLIN, "cardmochi": JST}
_UPBIT_STEP = 600


def expected_runs(provider: str, since: datetime, until: datetime) -> list[datetime]:
    """(since, until] 구간의 예정 실행 시각. 휴장일·장외 시간의 슬롯은 존재하지 않는다."""
    since, until = since.astimezone(UTC), until.astimezone(UTC)
    if provider == "upbit":
        t = (int(since.timestamp()) // _UPBIT_STEP + 1) * _UPBIT_STEP
        out = []
        while t <= until.timestamp():
            out.append(datetime.fromtimestamp(t, UTC))
            t += _UPBIT_STEP
        return out
    tz = _PROVIDER_TZ.get(provider)
    if tz is None:
        return []
    d, end = since.astimezone(tz).date() - timedelta(days=1), until.astimezone(tz).date() + timedelta(days=1)
    out: list[datetime] = []
    while d <= end:
        out += [s for s in _day_slots(provider, d) if since < s <= until]
        d += timedelta(days=1)
    return sorted(out)


def previous_expected_run(provider: str, now: datetime, n: int = 3, lookback_days: int = 10) -> datetime | None:
    """now 이전의 예정 실행 중 n번째로 최근인 시각 (없으면 None)"""
    runs = expected_runs(provider, now - timedelta(days=lookback_days), now)
    return runs[-n] if len(runs) >= n else None


def collect_failing(provider: str, *, last_success_at: datetime | None, created_at: datetime | None,
                    fail_streak: int, now: datetime, n: int = 3) -> bool:
    """실제 시도에서 연속 실패했거나, 예정된 슬롯 n번 동안 성공이 없으면 True.
    주말·휴일·야간에는 슬롯이 없으므로 수집이 멈춰 있어도 장애로 보지 않는다."""
    if fail_streak >= n:
        return True
    prev = previous_expected_run(provider, now, n)
    if prev is None:
        return False
    if last_success_at is None:
        return created_at is None or created_at < prev
    return last_success_at < prev


# ---------------------------------------------------------------- stale 판정
@dataclass(frozen=True)
class Freshness:
    stale: bool
    reason: str


_KIS_LIMIT = {"kis_kr": timedelta(minutes=30), "kis_overseas": timedelta(minutes=90)}
_KIS_DEFAULT_MIC = {"kis_kr": "XKRX", "kis_overseas": "XNYS"}
_CLOSE_GRACE = timedelta(minutes=30)   # 종가 실행(+15~40분)이 끝날 때까지는 장중 규칙 적용


def freshness(*, provider: str, exchange_mic: str | None, session: str, as_of: datetime | None,
              as_of_basis: str, fetched_at: datetime, now: datetime, meta: dict | None = None) -> Freshness:
    """data_stale 판정. as_of_basis='observed'(기준시각 미상)는 수집 시각(fetched_at)을 기준으로 삼는다."""
    meta = meta or {}
    ref = fetched_at if (as_of_basis == "observed" or as_of is None) else as_of
    age = now - ref

    if provider in _KIS_LIMIT:
        mic = exchange_mic or _KIS_DEFAULT_MIC[provider]
        last_session = last_closed_session(mic, now)
        in_grace = now < close_dt(mic, last_session) + _CLOSE_GRACE
        if market_state(mic, now) == "open" or in_grace:
            limit = _KIS_LIMIT[provider]
            if age > limit:
                return Freshness(True, f"장중 {int(age.total_seconds() // 60)}분 경과(한도 {int(limit.total_seconds() // 60)}분)")
            return Freshness(False, "장중 최신")
        if session == "close" and as_of is not None and local_date(mic, as_of) == last_session:
            return Freshness(False, "직전 거래일 종가")
        return Freshness(True, f"직전 거래일({last_session}) 종가가 아님")

    if provider == "upbit":
        return Freshness(age > timedelta(minutes=30), f"{int(age.total_seconds() // 60)}분 경과")

    if provider == "frankfurter":
        if as_of is None:
            return Freshness(True, "기준일 없음")
        rate_date = as_of.astimezone(BERLIN).date()
        bn = now.astimezone(BERLIN)
        expected = bn.date() if (is_target_day(bn.date()) and bn.time() >= time(16, 30)) else previous_target_day(bn.date())
        tolerated = previous_target_day(expected)  # 1영업일 지연 허용
        return Freshness(rate_date < tolerated, f"기준일 {rate_date} (기대 {expected})")

    if provider == "cardmochi":
        return Freshness(age > timedelta(days=14), f"{age.days}일 경과(주 1회 갱신)")

    days = int(meta.get("stale_days", 14))
    return Freshness(age > timedelta(days=days), f"{age.days}일 경과(기준 {days}일)")


# ---------------------------------------------------------------- 일별 스냅샷 기준일
def snapshot_date(provider: str, *, exchange_mic: str | None, session: str, as_of: datetime | None,
                  fetched_at: datetime) -> date:
    """수집한 날이 아니라 시장의 기준일로 저장한다"""
    ref = as_of or fetched_at
    if provider in _KIS_LIMIT:
        return local_date(exchange_mic or _KIS_DEFAULT_MIC[provider], ref)
    if provider == "frankfurter":
        return ref.astimezone(BERLIN).date()
    if provider == "cardmochi":
        return ref.astimezone(JST).date()
    return ref.astimezone(KST).date()   # upbit(KST 달력일)·manual·기타
