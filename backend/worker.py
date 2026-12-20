"""
작업 Worker 프로세스

실행: python -m backend.worker [--concurrency 3] [--once]

- 동시 실행 슬롯 N개(기본 3, 레거시 ThreadPoolExecutor와 동일)가 jobs 테이블에서 작업을 가져와 실행
- 실행 중에는 하트비트로 리스를 연장하고, 리스를 잃으면 결과를 기록하지 않음(펜싱)
- 평일 18:00(서버 로컬 시간, 레거시 동일) 주식 자동 수집 작업을 하루 1회만 등록
- SIGTERM/SIGINT 시 새 작업을 받지 않고 실행 중 작업을 마친 뒤 종료. 유예 시간(SHUTDOWN_GRACE_S) 안에 끝나지 않은 작업은
  대기열로 돌려놓고(체크포인트부터 재개) 종료한다. systemd TimeoutStopSec는 이 값보다 커야 한다 (M2)
- 주식 수집(네이버 직렬화·장시간)은 전용 슬롯에서만 실행해 영상 분석 슬롯을 점유하지 않음 (H5)
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import threading
import time
import uuid
from datetime import datetime

from backend.core.config import Settings, get_settings
from backend.core.db import close_thread_connections
from backend.core.bootstrap import bootstrap
from backend.services import jobs as jobq
from backend.services.pipeline import HANDLERS, JobContext, is_transient

log = logging.getLogger("worker")

LEASE_S = 120.0
HEARTBEAT_RETRY_S = 5.0        # 하트비트가 DB 오류로 실패하면 이 간격으로 재시도 (리스 만료 전까지)
POLL_IDLE_S = 1.0
SHUTDOWN_GRACE_S = float(os.environ.get("WORKER_SHUTDOWN_GRACE_S", "120"))
STOCK_TYPES = ["fetch_stock", "scheduled_stock_fetch"]
STOCK_SLOTS = 1
MARKET_TYPES = ["market_collect"]   # 시세 수집은 전용 슬롯 1개에서 직렬 실행 (영상 분석·주식 슬롯과 분리)
MARKET_SLOTS = 1
STOCK_RUN_HOUR = 18


class Worker:
    def __init__(self, settings: Settings, concurrency: int = 3, worker_tag: str | None = None,
                 stock_slots: int = STOCK_SLOTS, market_slots: int = MARKET_SLOTS):
        self.settings = settings
        self.concurrency = concurrency
        self.stock_slots = stock_slots
        self.market_slots = market_slots
        self.general_types = [t for t in HANDLERS if t not in STOCK_TYPES and t not in MARKET_TYPES]
        self.tag = worker_tag or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self.stop = threading.Event()
        self.threads: list[threading.Thread] = []

    # ---------------------------------------------------------- 실행 단위
    def run_one(self, slot_id: str, types: list[str] | None = None) -> bool:
        """작업 1개를 가져와 실행. 가져온 작업이 없으면 False."""
        job = jobq.claim(self.settings.db_path, slot_id, LEASE_S, types)
        if not job:
            return False
        handler = HANDLERS.get(job["type"])
        if handler is None:
            jobq.fail(self.settings.db_path, job["id"], slot_id, f"알 수 없는 작업 유형: {job['type']}", retryable=False)
            return True

        lost = threading.Event()
        done = threading.Event()

        def beat():
            """리스 연장. DB 잠금 등 일시 오류로 예외가 나도 스레드가 죽지 않고 재시도한다 (H4).
            행이 사라졌거나 다른 워커 소유(False)일 때만 리스 상실로 판단."""
            interval = LEASE_S / 3
            while not done.wait(interval):
                try:
                    ok = jobq.heartbeat(self.settings.db_path, job["id"], slot_id, LEASE_S)
                except Exception as e:
                    log.warning("job %s heartbeat failed (%s: %s) — %.0fs 후 재시도", job["id"], type(e).__name__, e,
                                HEARTBEAT_RETRY_S)
                    interval = HEARTBEAT_RETRY_S
                    continue
                interval = LEASE_S / 3
                if not ok:
                    lost.set()
                    return

        hb = threading.Thread(target=beat, daemon=True)
        hb.start()
        t0 = time.perf_counter()
        try:
            result = handler(JobContext(self.settings, job, slot_id, lost))
            if not lost.is_set():
                jobq.complete(self.settings.db_path, job["id"], slot_id, result)
            log.info("job %s %s done in %.1fs", job["id"], job["type"], time.perf_counter() - t0)
        except jobq.LeaseLost:
            log.warning("job %s lease lost", job["id"])
        except Exception as e:
            state = jobq.fail(self.settings.db_path, job["id"], slot_id, f"{type(e).__name__}: {e}", is_transient(e))
            log.warning("job %s %s failed (%s): %s", job["id"], job["type"], state, e)
        finally:
            done.set()
        return True

    def _loop(self, slot: str, types: list[str] | None) -> None:
        slot_id = f"{self.tag}#{slot}"
        try:
            while not self.stop.is_set():
                try:
                    if not self.run_one(slot_id, types):
                        self.stop.wait(POLL_IDLE_S)
                except Exception:
                    log.exception("worker slot %s error", slot_id)
                    self.stop.wait(POLL_IDLE_S * 5)
        finally:
            close_thread_connections()

    # ---------------------------------------------------------- 스케줄
    def enqueue_daily_stock_fetch(self, now: datetime | None = None) -> int | None:
        now = now or datetime.now()
        if now.weekday() >= 5:
            return None
        job_id, _ = jobq.enqueue(self.settings.db_path, "scheduled_stock_fetch", {"date": now.date().isoformat()},
                                 dedupe_key=f"stocks:{now.date().isoformat()}", once=True, max_attempts=2)
        return job_id

    def recover_missed_stock_fetch(self, now: datetime | None = None) -> int | None:
        """평일 18:00 이후에 Worker가 (재)시작되었거나 18:00에 내려가 있었다면 당일 수집을 등록 (L6).
        once 키(stocks:<날짜>)로 하루 1회만 — 정시 실행·재시작·다중 Worker가 겹쳐도 중복 없음.
        하루 이상 중단된 경우 빠진 날은 다음 수집이 최근 페이지(약 10거래일)를 다시 받으며 채움(INSERT OR IGNORE)."""
        now = now or datetime.now()
        if now.weekday() >= 5 or now.hour < STOCK_RUN_HOUR:
            return None
        return self.enqueue_daily_stock_fetch(now)

    def enqueue_market_due(self) -> int:
        from backend.market import runner

        try:
            return runner.enqueue_due(self.settings.db_path)
        except Exception:
            log.exception("시세 수집 일정 등록 실패")
            return 0

    def purge_old_jobs(self) -> int:
        n = jobq.purge(self.settings.db_path)
        if n:
            log.info("오래된 작업 기록 %d건 삭제", n)
        return n

    def start_scheduler(self):
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger
        from apscheduler.triggers.interval import IntervalTrigger

        sched = BackgroundScheduler()
        sched.add_job(self.enqueue_daily_stock_fetch, CronTrigger(day_of_week='mon-fri', hour=STOCK_RUN_HOUR, minute=0),
                      id='stock_daily_fetch', replace_existing=True, misfire_grace_time=6 * 3600, coalesce=True)
        # 18:00에 프로세스가 멈춰 있었던 경우를 위한 보정 (시작 시 1회 + 매시간, 멱등)
        sched.add_job(self.recover_missed_stock_fetch, IntervalTrigger(hours=1), id='stock_recover',
                      replace_existing=True, coalesce=True, next_run_time=datetime.now())
        # 시세: 매분 예정 슬롯을 once 키로 등록 (시작 시 즉시 1회 = 놓친 종가 실행 따라잡기, 휴장일엔 슬롯 없음)
        sched.add_job(self.enqueue_market_due, IntervalTrigger(minutes=1), id='market_due', replace_existing=True,
                      coalesce=True, max_instances=1, next_run_time=datetime.now())
        sched.add_job(self.purge_old_jobs, CronTrigger(hour=3, minute=30), id='jobs_purge', replace_existing=True,
                      coalesce=True, next_run_time=datetime.now())
        sched.start()
        return sched

    # ---------------------------------------------------------- 수명 주기
    def start(self) -> None:
        slots = [(f"g{i}", self.general_types) for i in range(self.concurrency)]
        slots += [(f"s{i}", STOCK_TYPES) for i in range(self.stock_slots)]
        slots += [(f"m{i}", MARKET_TYPES) for i in range(self.market_slots)]
        for name, types in slots:
            t = threading.Thread(target=self._loop, args=(name, types), name=f"worker-{name}", daemon=True)
            t.start()
            self.threads.append(t)

    def shutdown(self, timeout: float | None = None) -> int:
        """새 작업 수신 중단 → 유예 시간 동안 실행 중 작업 대기 → 남은 작업은 대기열로 반환. 반환된 작업 수를 돌려줌."""
        timeout = SHUTDOWN_GRACE_S if timeout is None else timeout
        self.stop.set()
        deadline = time.time() + timeout
        for t in self.threads:
            t.join(max(0.0, deadline - time.time()))
        if any(t.is_alive() for t in self.threads):
            n = jobq.release(self.settings.db_path, self.tag)
            log.warning("유예 시간(%.0fs) 초과 — 실행 중이던 작업 %d건을 대기열로 반환(체크포인트부터 재개)", timeout, n)
            return n
        return 0

    def drain(self, timeout: float = 60) -> None:
        """대기 중 작업이 없을 때까지 실행 (테스트·일회성 실행용)"""
        deadline = time.time() + timeout
        slot = f"{self.tag}#drain"
        while time.time() < deadline and self.run_one(slot):
            pass


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--concurrency", type=int, default=3)
    ap.add_argument("--once", action="store_true", help="대기 작업을 모두 처리하고 종료")
    ap.add_argument("--no-scheduler", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    settings = get_settings()
    bootstrap(settings)
    w = Worker(settings, args.concurrency)
    log.info("worker %s 시작 (env=%s, llm=%s, db=%s)", w.tag, settings.app_env, settings.llm_mode, settings.db_path)
    if args.once:
        w.drain(timeout=3600)
        return

    sched = None if args.no_scheduler else w.start_scheduler()
    w.start()
    serve(w, sched)


def serve(w: Worker, sched=None) -> None:
    """SIGINT/SIGTERM을 받을 때까지 실행한 뒤 우아하게 종료 (systemd stop → SIGTERM)"""
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.wait(0.5):  # 타임아웃 대기: Windows에서도 시그널 핸들러가 실행될 수 있게
        pass
    log.info("종료 신호 수신 — 실행 중 작업 완료 대기 (최대 %.0fs)", SHUTDOWN_GRACE_S)
    if sched:
        sched.shutdown(wait=False)
    returned = w.shutdown()
    log.info("worker 종료 (대기열로 반환한 작업 %d건)", returned)


if __name__ == "__main__":
    main()
