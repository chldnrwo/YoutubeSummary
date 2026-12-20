"""수집 엔진 — provider 모듈은 PROVIDERS에서 이름으로만 찾는다 (공급원별 분기 없음)"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from backend.market import store
from backend.market.models import FetchResult, SourceRef, utcnow
from backend.market.providers import PROVIDERS
from backend.market.redact import get_logger, mask

log = get_logger("backend.market.engine")


@dataclass
class CollectSummary:
    provider: str
    skipped: str | None = None
    total: int = 0
    ok: int = 0
    failed: int = 0
    applied: int = 0
    errors: list[str] = field(default_factory=list)


def collect(db: Path, provider: str, *, refs: list[SourceRef] | None = None,
            clock: Callable[[], datetime] = utcnow,
            guard: Callable[[sqlite3.Connection], None] | None = None) -> CollectSummary:
    """활성 source를 수집해 저장한다. 종목 단위 실패는 직전 정상값을 유지하고 health에만 기록한다."""
    s = CollectSummary(provider)
    mod = PROVIDERS.get(provider)
    if mod is None:
        s.skipped = "unknown_provider"
        return s
    if not mod.is_configured():
        s.skipped = "not_configured"
        return s
    targets = refs if refs is not None else store.load_sources(db, provider)
    uniq: dict[str, SourceRef] = {}
    for r in targets:                                   # (provider, external_id) 중복 제거 — 같은 종목은 1회만 호출
        uniq.setdefault(r.external_id, r)
    s.total = len(uniq)
    if not uniq:
        return s
    fetched_at = clock()                                # 요청 시작 시각 = 순서 판단 기준
    try:
        results = mod.fetch(list(uniq.values()), db)
    except Exception as e:                              # provider 계약 위반이어도 엔진은 죽지 않는다
        log.warning("%s 수집 예외: %s", provider, mask(f"{type(e).__name__}: {e}"))
        results = [FetchResult(r, error=f"{type(e).__name__}") for r in uniq.values()]
    by_src = {r.ref.external_id: r for r in results}
    for r in uniq.values():
        res = by_src.get(r.external_id) or FetchResult(r, error="공급원이 결과를 반환하지 않았습니다")
        if res.skipped is not None:
            s.skipped = res.skipped
            continue
        s.applied += store.record_result(db, res, fetched_at=fetched_at, attempted_at=fetched_at, guard=guard)
        if res.error is None and res.quotes:
            s.ok += 1
        else:
            s.failed += 1
            s.errors.append(f"{r.external_id}: {mask(res.error or '시세 없음')[:120]}")
    return s
