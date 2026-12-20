"""CardMochi 가격 API — 일본판 밀봉 박스·팩 추정가(price_type=estimate, 통화 JPY)

- `/sealed` 1회 호출로 해당 게임의 밀봉 상품 전체 가격을 받는다(복수 ID 조회가 없고 /bulk는 Pro 전용).
  이 호출은 월 호출 1회 + 세트 읽기 1회로 센다(Free: 월 5,000회·일 200회·세트 읽기 월 50회).
- `/meta`(키 불필요·사용량 미집계)의 published가 마지막 수집 때와 같고 모든 source에 시세가 있으면 `/sealed`를 호출하지 않는다.
- 일본판만 제공한다(한국판 없음). 상품 meta.edition이 jp가 아니면 거부한다.
- 무료 플랜 약관: 화면에 "Prices from CardMochi" 출처 표기가 필요하고 비상업 용도로만 쓴다.
- 인증은 Authorization: Bearer 헤더만 쓴다(URL에 키를 넣으면 서버가 400으로 거부).
"""
from __future__ import annotations

import json
import os
from datetime import datetime, time
from pathlib import Path
from typing import Sequence

from backend.market import http, kis_token, ratelimit, store
from backend.market.calendars import JST
from backend.market.models import (AsOfBasis, FetchResult, InvalidValue, PriceType, ProductInfo, Quote, Session,
                                   SourceRef, parse_price)
from backend.market.redact import mask

NAME = "cardmochi"
ASSET_CLASSES = ("CARD_BOX", "CARD_PACK", "CARD_DECK")
PRICE_TYPES = (PriceType.ESTIMATE,)
EDITIONS = ("jp",)
BASE = "https://cardmochi.com/api/v1"
HOSTS = frozenset({"cardmochi.com:443"})
ALLOWED_PATHS = {("GET", "/api/v1/meta"), ("GET", "/api/v1/sealed")}
GAMES = ("pokemon", "onepiece", "dragonball")


def is_configured() -> bool:
    return bool(os.environ.get("CARDMOCHI_API_KEY"))


def _check(method: str, path: str) -> None:
    if (method, path.rstrip("/")) not in ALLOWED_PATHS:
        raise http.HostNotAllowed(f"허용되지 않은 CardMochi 요청: {method} {path}")


def _state_path() -> Path:
    return kis_token.state_dir() / "cardmochi_state.json"


def _read_state() -> dict:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_state(d: dict) -> None:
    p = _state_path()
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    os.replace(tmp, p)


def _published(db: Path) -> str | None:
    try:
        data = http.request_json("GET", BASE + "/meta", db=db, hosts=HOSTS, bucket=ratelimit.CARDMOCHI_META,
                                 check=_check, retries=1).data
        return (data.get("data") or {}).get("published")
    except (http.HttpError, AttributeError):
        return None


def _quote(item: dict) -> Quote:
    if item.get("kind") != "sealed":
        raise InvalidValue("밀봉 상품이 아닙니다")
    jp = (item.get("price") or {}).get("jp")
    if not jp or jp.get("value") is None:
        raise InvalidValue("일본 가격이 없습니다")
    if jp.get("currency") != "JPY":
        raise InvalidValue("통화가 JPY가 아닙니다")
    d = datetime.fromisoformat(jp["date"]).date()
    return Quote(parse_price(jp["value"]), "JPY", PriceType.ESTIMATE, Session.NONE,
                 datetime.combine(d, time(0, 0), tzinfo=JST), AsOfBasis.SOURCE,
                 extra={"confidence": jp.get("confidence"), "approx": bool(jp.get("approx")), "edition": "jp"})


def fetch(refs: Sequence[SourceRef], db: Path) -> list[FetchResult]:
    out: list[FetchResult] = []
    valid: list[SourceRef] = []
    for r in refs:
        ed = r.instrument_meta.get("edition", "jp")
        if ed not in EDITIONS:                       # 한국판 상품은 이 공급원에서 가져오지 않는다
            out.append(FetchResult(r, error=f"edition '{ed}'은(는) CardMochi(일본판 전용)에서 제공하지 않습니다"))
        else:
            valid.append(r)
    if not valid:
        return out
    key = os.environ.get("CARDMOCHI_API_KEY", "")
    published = _published(db)
    state = _read_state()
    have = {q["source_id"] for q in store.latest_quotes(db, [r.source_id for r in valid])}
    if published and state.get("published") == published and all(r.source_id in have for r in valid):
        return out + [FetchResult(r, skipped="unchanged") for r in valid]   # 데이터가 갱신되지 않음 → 호출 생략
    by_game: dict[str, list[SourceRef]] = {}
    for r in valid:
        by_game.setdefault(r.meta.get("game") or r.instrument_meta.get("game") or "pokemon", []).append(r)
    all_ok = True
    for game, group in by_game.items():
        try:
            res = http.request_json("GET", BASE + "/sealed", db=db, hosts=HOSTS, bucket=ratelimit.CARDMOCHI,
                                    also=(ratelimit.CARDMOCHI_SET,), check=_check, params={"game": game},
                                    headers={"Authorization": f"Bearer {key}"}).data
            items = {i.get("id"): i for i in (res.get("data") or []) if isinstance(i, dict)}
        except (ratelimit.QuotaExceeded, ratelimit.WaitTooLong) as e:
            out += [FetchResult(r, skipped="quota") for r in group]       # 한도 보호는 장애가 아니다
            all_ok = False
            continue
        except (http.HttpError, AttributeError, TypeError) as e:
            out += [FetchResult(r, error=mask(str(e)) or "CardMochi 호출 실패") for r in group]
            all_ok = False
            continue
        for r in group:
            item = items.get(r.external_id)
            if item is None:
                out.append(FetchResult(r, error="CardMochi 응답에 상품이 없습니다"))
                all_ok = False
                continue
            try:
                out.append(FetchResult(r, quotes=(_quote(item),)))
            except (InvalidValue, ValueError, KeyError) as e:
                out.append(FetchResult(r, error=f"검증 실패: {e}"))
                all_ok = False
    if all_ok and published:
        _write_state({"published": published})
    return out


def validate(external_id: str, db: Path) -> ProductInfo:
    raise InvalidValue("CardMochi 상품은 /sealed 조회로만 확인할 수 있습니다 — search를 사용하세요")


def search(q: str, db: Path) -> list[ProductInfo]:
    key = os.environ.get("CARDMOCHI_API_KEY", "")
    if not key or not q.strip():
        return []
    data = http.request_json("GET", BASE + "/sealed", db=db, hosts=HOSTS, bucket=ratelimit.CARDMOCHI,
                             also=(ratelimit.CARDMOCHI_SET,), check=_check, params={"game": "pokemon"},
                             headers={"Authorization": f"Bearer {key}"}).data
    ql = q.strip().lower()
    out = []
    for i in data.get("data") or []:
        name = i.get("name") or {}
        label = f"{i.get('id', '')} {name.get('en') or ''} {name.get('ja') or ''}"
        if ql in label.lower() and (i.get("price") or {}).get("jp"):
            out.append(ProductInfo(i["id"], name.get("ja") or name.get("en") or i["id"], "JPY", "CARD_BOX",
                                   extra={"sealedKind": i.get("sealedKind"), "edition": "jp"}))
    return out[:30]
