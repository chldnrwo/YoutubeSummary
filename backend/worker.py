"""
작업 Worker 프로세스

실행: python -m backend.worker [--concurrency 3] [--once]

- 동시 실행 슬롯 N개(기본 3, 레거시 ThreadPoolExecutor와 동일)가 jobs 테이블에서 작업을 가져와 실행
- 실행 중에는 하트비트로 리스를 연장하고, 리스를 잃으면 결과를 기록하지 않음(펜싱)
- 평일 18:00(서버 로컬 시간, 레거시 동일) 주식 자동 수집 작업을 하루 1회만 등록
- SIGTERM/SIGINT 시 새 작업을 받지 않고 실행 중 작업을 마친 뒤 종료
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
from backend.core.migrations import migrate
from backend.services import jobs as jobq
from backend.services.pipeline import HANDLERS, JobContext, is_transient

log = logging.getLogger("worker")

LEASE_S = 120.0
POLL_IDLE_S = 1.0


def bootstrap(settings: Settings) -> None:
    """프로세스 공통 초기화: 스키마, mock/SDK 키, Chroma 진입점"""
    from backend.core import chroma, llm_mock

    migrate(settings.db_path)
    if not llm_mock.install_if_configured():
        import google.generativeai as genai
        if settings.google_api_key:
            genai.configure(api_key=settings.google_api_key)  # 구 SDK 전역 키 (ADR-008: 프로세스 단위 단일 키)
    chroma.configure(settings)
    chroma.install_client_redirect(settings)


class Worker:
    def __init__(self, settings: Settings, concurrency: int = 3, worker_tag: str | None = None):
        self.settings = settings
        self.concurrency = concurrency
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
            while not done.wait(LEASE_S / 3):
                if not jobq.heartbeat(self.settings.db_path, job["id"], slot_id, LEASE_S):
                    lost.set()
                    return

        hb = threading.Thread(target=beat, daemon=True)
        hb.start()
        t0 = time.perf_counter()
        try:
            result = handler(JobContext(self.settings, job, slot_id))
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

    def _loop(self, slot: int) -> None:
        slot_id = f"{self.tag}#{slot}"
        try:
            while not self.stop.is_set():
                try:
                    if not self.run_one(slot_id):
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

    def start_scheduler(self):
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger

        sched = BackgroundScheduler()
        sched.add_job(self.enqueue_daily_stock_fetch, CronTrigger(day_of_week='mon-fri', hour=18, minute=0),
                      id='stock_daily_fetch', replace_existing=True)
        sched.start()
        return sched

    # ---------------------------------------------------------- 수명 주기
    def start(self) -> None:
        for i in range(self.concurrency):
            t = threading.Thread(target=self._loop, args=(i,), name=f"worker-{i}", daemon=True)
            t.start()
            self.threads.append(t)

    def shutdown(self, timeout: float = 300) -> None:
        self.stop.set()
        for t in self.threads:
            t.join(timeout)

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
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    stop.wait()
    log.info("종료 신호 수신 — 실행 중 작업 완료 대기")
    if sched:
        sched.shutdown(wait=False)
    w.shutdown()


if __name__ == "__main__":
    main()
