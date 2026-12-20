"""
프로세스 간 공유 호출 한도 (같은 SQLite DB를 쓰는 CLI·Worker·API가 합산됨)

방식: '전송 직전 획득'. 슬롯을 미리 예약해 두지 않고, 보내기 직전에 BEGIN IMMEDIATE 안에서
  (next_at, penalty_until)을 확인하고 통과한 경우에만 next_at = now + interval 로 갱신한다.
- 지연된 프로세스들이 예약 슬롯으로 한꺼번에 발사하는 일이 없다 (획득은 1건당 1회).
- 429/EGW00201 등으로 걸린 벌칙(penalty_until)은 모든 프로세스가 획득 시점마다 확인한다.
- 재시도도 매번 acquire를 거치므로 사용량·일일/월 상한에 포함된다.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from backend.core.db import get_conn, transaction


@dataclass(frozen=True)
class Bucket:
    name: str
    interval: float                 # 요청 간 최소 간격(초). 0이면 사용량만 집계
    cap: int | None = None          # period당 상한 (None이면 무제한)
    period: str = "day"             # 'day' | 'month' (UTC 기준)


KIS_REST_REAL = Bucket("kis_rest", 0.5)     # 실연동에서 신규 키가 0.1초 간격에 EGW00201을 받아 보수적으로 2건/초
KIS_REST_MOCK = Bucket("kis_rest", 1.0)
KIS_TOKEN = Bucket("kis_token", 65.0)       # 발급 1분 1회 + 여유
UPBIT = Bucket("upbit", 0.125)              # 10건/초 한도 안
FRANKFURTER = Bucket("frankfurter", 1.0, 500)
CARDMOCHI = Bucket("cardmochi", 6.5, 150)   # 무료: 분 10건·일 200건 → 일 150건으로 여유
CARDMOCHI_META = Bucket("cardmochi_meta", 2.0)   # /meta는 키·사용량 불필요 — 예의상 간격만
CARDMOCHI_SET = Bucket("cardmochi_set", 0.0, 40, "month")   # 세트 읽기 월 50건 중 40건


class QuotaExceeded(Exception):
    def __init__(self, bucket: str, cap: int, period: str):
        super().__init__(f"{bucket}: {period} 상한 {cap}건 도달")
        self.bucket, self.cap, self.period = bucket, cap, period


class WaitTooLong(Exception):
    pass


def _now() -> float:
    return time.time()


def _sleep(s: float) -> None:
    time.sleep(s)


def period_key(now: float, period: str) -> str:
    dt = datetime.fromtimestamp(now, timezone.utc)
    return dt.strftime("%Y-%m" if period == "month" else "%Y-%m-%d")


def _try_grant(db: Path, b: Bucket, clock: Callable[[], float]) -> tuple[bool, float]:
    with transaction(db) as c:   # BEGIN IMMEDIATE
        now = clock()
        if b.interval > 0:
            row = c.execute("SELECT next_at, penalty_until FROM market_rate_limits WHERE bucket = ?", (b.name,)).fetchone()
            ready = max(row[0], row[1]) if row else 0.0
            if ready > now:
                return False, ready
        key = period_key(now, b.period)
        if b.cap is not None:
            used = c.execute("SELECT calls FROM market_usage_daily WHERE bucket = ? AND day = ?", (b.name, key)).fetchone()
            if used and used[0] >= b.cap:
                raise QuotaExceeded(b.name, b.cap, b.period)
        if b.interval > 0:
            c.execute("""INSERT INTO market_rate_limits(bucket, next_at, penalty_until, updated_at) VALUES (?, ?, 0, ?)
                         ON CONFLICT(bucket) DO UPDATE SET next_at = excluded.next_at, updated_at = excluded.updated_at""",
                      (b.name, now + b.interval, now))
        c.execute("""INSERT INTO market_usage_daily(bucket, day, calls) VALUES (?, ?, 1)
                     ON CONFLICT(bucket, day) DO UPDATE SET calls = calls + 1""", (b.name, key))
        return True, now


def acquire(db: Path, bucket: Bucket, *, clock: Callable[[], float] | None = None,
            sleep: Callable[[float], None] | None = None, max_wait: float = 120.0) -> float:
    """요청 1건을 보낼 권리를 얻는다 (필요하면 대기). 획득 시각을 반환. 상한이면 QuotaExceeded."""
    clock = clock or _now
    sleep = sleep or _sleep
    start = clock()
    while True:
        granted, t = _try_grant(db, bucket, clock)
        if granted:
            return t
        if t - start > max_wait:
            raise WaitTooLong(f"{bucket.name}: {t - start:.0f}초 이상 대기해야 합니다")
        sleep(min(max(t - clock(), 0.001), 0.25))


def penalize(db: Path, bucket: str, seconds: float, *, clock: Callable[[], float] | None = None) -> None:
    """모든 프로세스가 이 시각까지 해당 버킷 요청을 보내지 않게 한다 (429·EGW00201 수신 시)"""
    now = (clock or _now)()
    with transaction(db) as c:
        c.execute("""INSERT INTO market_rate_limits(bucket, next_at, penalty_until, updated_at) VALUES (?, 0, ?, ?)
                     ON CONFLICT(bucket) DO UPDATE SET penalty_until = MAX(penalty_until, excluded.penalty_until),
                                                       updated_at = excluded.updated_at""",
                  (bucket, now + seconds, now))


def usage(db: Path, bucket: str, key: str) -> int:
    row = get_conn(db).execute("SELECT calls FROM market_usage_daily WHERE bucket = ? AND day = ?", (bucket, key)).fetchone()
    return row[0] if row else 0
