"""시세 수집 작업 등록(스케줄)과 실행(핸들러)

스케줄: APScheduler가 매분 enqueue_due()를 호출하면, calendars.expected_runs()가 정의한 예정 슬롯 중
아직 등록되지 않은 것을 once 키로 등록한다. 휴장일·장외 시간에는 슬롯 자체가 없고, Worker가 내려가 있던 동안
놓친 종가 실행은 유예 시간(2시간) 안에서 시작 시 따라잡는다. 장중 tick은 5분 안에 못 잡으면 버린다.
수집 작업은 전용 market 슬롯 1개에서 직렬로 실행된다.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.market import calendars, engine
from backend.market.models import to_iso
from backend.market.providers import PROVIDERS
from backend.services import jobs as jobq

log = logging.getLogger("market.runner")

JOB_TYPE = "market_collect"
SCHEDULED = ("kis_kr", "kis_overseas", "upbit", "frankfurter", "cardmochi")
TICK_GRACE = timedelta(minutes=5)
CLOSE_GRACE = timedelta(hours=2)


def slot_kind(provider: str, slot: datetime) -> str:
    """'tick'(장중·주기 수집) 또는 'close'(그날의 마지막 슬롯·일 단위 수집)"""
    if provider == "upbit":
        return "tick"
    if provider in ("kis_kr", "kis_overseas"):
        return "close" if not calendars.expected_runs(provider, slot, slot + timedelta(hours=6)) else "tick"
    return "close"


def enqueue_slot(db: Path, provider: str, slot: datetime) -> tuple[int, bool]:
    kind = slot_kind(provider, slot)
    return jobq.enqueue(db, JOB_TYPE, {"provider": provider, "slot": to_iso(slot), "kind": kind},
                        dedupe_key=f"market:{provider}:{to_iso(slot)}", once=True,
                        max_attempts=3 if kind == "close" else 1)


def enqueue_due(db: Path, now: datetime | None = None) -> int:
    """지금 등록해야 하는 슬롯을 모두 등록하고 새로 만든 작업 수를 반환 (멱등)"""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    created = 0
    for provider in SCHEDULED:
        if provider not in PROVIDERS:
            continue
        for slot in calendars.expected_runs(provider, now - CLOSE_GRACE, now):
            if now - slot > (TICK_GRACE if slot_kind(provider, slot) == "tick" else CLOSE_GRACE):
                continue
            created += enqueue_slot(db, provider, slot)[1]
    return created


def enqueue_manual(db: Path, provider: str) -> tuple[int, bool]:
    """'지금 수집' — 같은 공급원의 대기·실행 중 작업이 있으면 그것을 돌려준다"""
    return jobq.enqueue(db, JOB_TYPE, {"provider": provider, "kind": "manual"},
                        dedupe_key=f"market:{provider}:manual", max_attempts=1)


def run_job(ctx) -> dict:
    """market_collect 핸들러 본체 (pipeline.py의 얇은 래퍼가 호출)"""
    p = ctx.job["payload"]
    provider = p["provider"]

    def guard(conn):  # 리스를 잃은 늦은 쓰기를 같은 트랜잭션에서 차단 (펜싱)
        jobq.checkpoint_in(conn, ctx.job["id"], ctx.worker_id, {})

    ctx.check_lease()
    s = engine.collect(ctx.db, provider, guard=guard)
    out = {"provider": provider, "skipped": s.skipped, "total": s.total, "ok": s.ok, "failed": s.failed,
           "applied": s.applied, "errors": s.errors[:5]}
    if s.total and s.ok == 0 and s.failed == s.total and p.get("kind") == "close":
        raise ConnectionError(f"{provider} 종가 수집 전부 실패: {s.errors[:1]}")   # 일시 오류로 재시도
    return out
