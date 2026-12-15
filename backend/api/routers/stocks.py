"""주식 데이터·컨센서스·관심 그룹"""
from __future__ import annotations

import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from backend.api.deps import current_user, get_app_settings, not_found
from backend.core.config import Settings
from backend.services import jobs as jobq
from backend.services import stocks
from backend.services.auth import SessionUser

router = APIRouter(prefix="/api", tags=["stocks"])
StockType = Literal["DAILY", "CONSENSUS"]


@router.get("/stocks/search")
async def search(q: str = Query(min_length=1, max_length=40), user: SessionUser = Depends(current_user)):
    """KRX 상장 목록 검색 (목록은 프로세스 메모리에 1회 캐시 — 원본 동작)"""
    from backend.services.market_fetch_core import search_stocks

    return {"items": await run_in_threadpool(search_stocks, q.strip())}


@router.get("/stocks")
def list_stocks(type: StockType = "DAILY", user: SessionUser = Depends(current_user),
                settings: Settings = Depends(get_app_settings)):
    return {"items": stocks.list_watched(settings.db_path, user.user_id, type)}


class AddStockIn(BaseModel):
    symbol: str = Field(pattern=r"^\d{6}$")
    name: str | None = None
    type: StockType = "DAILY"
    group_id: int | None = None


@router.post("/stocks")
def add_stock(body: AddStockIn, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    if not stocks.owns_group(settings.db_path, user.user_id, body.group_id):
        raise not_found("그룹")
    name = body.name
    if not name:  # 레거시: 6자리 코드 직접 입력 시 네이버에서 종목명 확인
        from backend.services.market_fetch_core import fetch_naver_stock_name

        name = fetch_naver_stock_name(body.symbol)
        if not name:
            raise HTTPException(422, f"종목코드 {body.symbol}을 찾을 수 없습니다.")
    sid = stocks.get_or_create_stock(settings.db_path, user.user_id, body.symbol, name, body.type, body.group_id)
    return {"id": sid, "name": name}


@router.delete("/stocks/{stock_id}")
def delete_stock(stock_id: int, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    if not stocks.delete_stock(settings.db_path, user.user_id, stock_id):
        raise not_found("종목")
    return {"ok": True}


@router.get("/stocks/{stock_id}/prices")
def prices(stock_id: int, limit: int = Query(50, ge=1, le=9999), user: SessionUser = Depends(current_user),
           settings: Settings = Depends(get_app_settings)):
    rows = stocks.daily_prices(settings.db_path, user.user_id, stock_id, limit)
    if rows is None:
        raise not_found("종목")
    return {"items": rows}


@router.get("/stocks/{stock_id}/consensus")
def consensus(stock_id: int, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    rows = stocks.consensus_data(settings.db_path, user.user_id, stock_id)
    if rows is None:
        raise not_found("종목")
    return {"items": rows}


@router.get("/consensus/summary")
def consensus_summary(user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    return {"items": stocks.consensus_summary(settings.db_path, user.user_id)}


def _enqueue_fetch(settings: Settings, user_id: int, stock: dict) -> int:
    kind = "consensus" if stock.get("stock_type") == "CONSENSUS" else "daily"
    return jobq.enqueue(settings.db_path, "fetch_stock",
                        {"stock_id": stock["id"], "symbol": stock["symbol"], "kind": kind, "pages": 25},
                        user_id=user_id, dedupe_key=f"fetch:{stock['id']}:{kind}")[0]


@router.post("/stocks/{stock_id}/fetch")
def fetch_one(stock_id: int, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    stock = stocks.get_stock(settings.db_path, user.user_id, stock_id)
    if stock is None:
        raise not_found("종목")
    return {"job_id": _enqueue_fetch(settings, user.user_id, stock)}


@router.post("/stocks/fetch-all")
def fetch_all(type: StockType = "DAILY", user: SessionUser = Depends(current_user),
              settings: Settings = Depends(get_app_settings)):
    ids = []
    for s in stocks.list_watched(settings.db_path, user.user_id, type):
        ids.append(_enqueue_fetch(settings, user.user_id, {**s, "stock_type": type}))
    return {"job_ids": ids}


# ---------------------------------------------------------------- 그룹
@router.get("/stock-groups")
def groups(type: StockType = "DAILY", user: SessionUser = Depends(current_user),
           settings: Settings = Depends(get_app_settings)):
    return {"items": stocks.list_groups(settings.db_path, user.user_id, type)}


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    type: StockType = "DAILY"


@router.post("/stock-groups")
def create_group(body: GroupIn, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    return {"id": stocks.create_group(settings.db_path, user.user_id, body.name.strip(), body.type)}


@router.delete("/stock-groups/{group_id}")
def delete_group(group_id: int, user: SessionUser = Depends(current_user), settings: Settings = Depends(get_app_settings)):
    if not stocks.delete_group(settings.db_path, user.user_id, group_id):
        raise not_found("그룹")
    return {"ok": True}
