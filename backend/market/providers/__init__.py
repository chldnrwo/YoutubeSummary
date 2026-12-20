"""공급원 등록부 — 새 공급원은 모듈 1개와 아래 딕셔너리 1줄이면 된다 (엔진·DB 스키마 수정 없음).

모듈 계약: NAME, ASSET_CLASSES, PRICE_TYPES, EDITIONS, is_configured(), fetch(refs, db) -> list[FetchResult],
validate(external_id, db) -> ProductInfo, search(q, db) -> list[ProductInfo]
"""
from __future__ import annotations

from types import ModuleType

from backend.market.providers import cardmochi, frankfurter, kis_kr, kis_overseas, manual, upbit

PROVIDERS: dict[str, ModuleType] = {
    upbit.NAME: upbit,
    frankfurter.NAME: frankfurter,
    kis_kr.NAME: kis_kr,
    kis_overseas.NAME: kis_overseas,
    cardmochi.NAME: cardmochi,
    manual.NAME: manual,
}
