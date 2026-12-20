"""평가가 선택 — 상품의 meta.valuation 순서에서 stale이 아닌 첫 시세를 고르고 근거를 함께 반환한다"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from backend.core.db import get_conn
from backend.market import calendars, store
from backend.market.models import utcnow

DEFAULT_ORDER = {
    "KR_STOCK": ["trade/close", "trade/regular"], "US_STOCK": ["trade/close", "trade/regular"],
    "CRYPTO": ["trade/continuous"], "FX": ["reference/none"],
    "CARD_BOX": ["trade/none", "estimate/none", "ask/none"], "CARD": ["trade/none", "estimate/none", "ask/none"],
}


def pick(db: Path, instrument_id: int, now: datetime | None = None) -> dict | None:
    """없으면 None. 모든 후보가 stale이면 가장 우선순위가 높은 후보를 stale=True로 반환한다(화면에서 경고)."""
    now = now or utcnow()
    inst = get_conn(db).execute("SELECT asset_class, meta_json FROM market_instruments WHERE id = ?",
                                (instrument_id,)).fetchone()
    if inst is None:
        return None
    order = json.loads(inst["meta_json"]).get("valuation") or DEFAULT_ORDER.get(inst["asset_class"], ["trade/none"])
    refs = [r for r in store.load_sources(db, active_only=False) if r.instrument_id == instrument_id]
    quotes = {(r.source_id, f"{q['price_type']}/{q['session']}"): (r, q)
              for r in refs for q in store.latest_quotes(db, [r.source_id])}
    first_stale = None
    for key in order:
        cands = []
        for (sid, k), (r, q) in quotes.items():
            if k != key:
                continue
            as_of, fetched = store.parse_row_times(q)
            f = calendars.freshness(provider=r.provider, exchange_mic=r.exchange, session=q["session"], as_of=as_of,
                                    as_of_basis=q["as_of_basis"], fetched_at=fetched, now=now, meta=r.meta)
            cands.append({"price": q["price"], "currency": q["currency"], "price_type": q["price_type"],
                          "session": q["session"], "provider": r.provider, "external_id": r.external_id,
                          "as_of": q["as_of"], "as_of_basis": q["as_of_basis"], "fetched_at": q["fetched_at"],
                          "stale": f.stale, "stale_reason": f.reason})
        cands.sort(key=lambda c: c["fetched_at"], reverse=True)
        for c in cands:
            if not c["stale"]:
                return c
        if cands and first_stale is None:
            first_stale = cands[0]
    return first_stale
