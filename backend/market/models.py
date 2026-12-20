"""
시세 공통 모델과 숫자·시각 검증

- 가격은 Decimal만 사용합니다. float·bool·지수 표기·공백·쉼표·부호가 있는 문자열은 거부합니다.
- DB의 CHECK는 2차 방어선이고, 1차 검증은 여기(parse_decimal)입니다.
- 시각은 UTC 고정 폭 문자열(YYYY-MM-DDTHH:MM:SS.ffffffZ)로 저장하므로 문자열 비교가 곧 시간 비교입니다.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import StrEnum
from typing import Any, Mapping


class InvalidValue(ValueError):
    """가격·통화·시각 등 값이 유효하지 않음"""


class PriceType(StrEnum):
    TRADE = "trade"          # 실제 체결가
    ASK = "ask"              # 판매 호가(즉시 구매가)
    BID = "bid"              # 구매 호가(즉시 판매가)
    ESTIMATE = "estimate"    # 공급원 추정가
    REFERENCE = "reference"  # 기준환율 (체결된 환율이 아님)


class Session(StrEnum):
    REGULAR = "regular"        # 정규장 장중
    CLOSE = "close"            # 정규장 종가(확정)
    EXTENDED = "extended"      # 장외(시간외·프리/애프터)
    CONTINUOUS = "continuous"  # 24시간 시장
    NONE = "none"              # 환율·카드·수동


class AsOfBasis(StrEnum):
    SOURCE = "source"                # 원천이 준 시각 (체결·기준 시각)
    SESSION_CLOSE = "session_close"  # 세션 마감 시각으로 추정
    OBSERVED = "observed"            # 기준시각 미상 — 수집 시각만 있음 (as_of는 None)


# ---------------------------------------------------------------- 숫자
MAX_PRICE = Decimal(10) ** 13
MIN_PRICE = Decimal("0.0000000001")
MAX_DECIMALS = 10
RATE_MIN = Decimal("0.0001")
RATE_MAX = Decimal(100000)

_STR_RE = re.compile(r"^[0-9]{1,14}(?:\.[0-9]{1,10})?$")  # 부호·지수·공백·쉼표 불가


def parse_decimal(value: Any, *, lo: Decimal, hi: Decimal, max_decimals: int = MAX_DECIMALS, name: str = "값") -> Decimal:
    """외부 입력을 검증된 Decimal로 변환 (정규화됨). 실패하면 InvalidValue."""
    if isinstance(value, bool) or isinstance(value, float):
        raise InvalidValue(f"{name}: {type(value).__name__} 형식은 허용하지 않습니다")
    if isinstance(value, int):
        d = Decimal(value)
    elif isinstance(value, Decimal):
        d = value
    elif isinstance(value, str):
        if not _STR_RE.match(value):
            raise InvalidValue(f"{name}: 숫자 형식이 올바르지 않습니다")
        d = Decimal(value)
    else:
        raise InvalidValue(f"{name}: 지원하지 않는 형식({type(value).__name__})")
    if not d.is_finite():
        raise InvalidValue(f"{name}: 유한한 수가 아닙니다")
    if d.adjusted() > 20:  # 1E+999999 같은 값을 normalize 하기 전에 차단
        raise InvalidValue(f"{name}: 범위를 벗어났습니다")
    d = d.normalize()
    exp = d.as_tuple().exponent
    if isinstance(exp, int) and -exp > max_decimals:
        raise InvalidValue(f"{name}: 소수 자릿수가 {max_decimals}자리를 넘습니다")
    if d < lo or d > hi:
        raise InvalidValue(f"{name}: 허용 범위({lo}~{hi})를 벗어났습니다")
    return d


def parse_price(value: Any) -> Decimal:
    return parse_decimal(value, lo=MIN_PRICE, hi=MAX_PRICE, name="가격")


def parse_rate(value: Any) -> Decimal:
    return parse_decimal(value, lo=RATE_MIN, hi=RATE_MAX, name="환율")


def format_decimal(d: Decimal) -> str:
    """지수 표기 없는 문자열 (DB 저장용)"""
    return format(d.normalize(), "f")


_CUR_RE = re.compile(r"^[A-Z]{3}$")


def parse_currency(value: Any) -> str:
    if not isinstance(value, str) or not _CUR_RE.match(value):
        raise InvalidValue("통화는 ISO 4217 대문자 3자리여야 합니다")
    return value


# ---------------------------------------------------------------- 시각
_ISO_FMT = "%Y-%m-%dT%H:%M:%S.%fZ"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise InvalidValue("시각은 시간대 정보가 있어야 합니다")
    return dt.astimezone(timezone.utc).strftime(_ISO_FMT)


def from_iso(s: str) -> datetime:
    return datetime.strptime(s, _ISO_FMT).replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- 모델
@dataclass(frozen=True)
class Quote:
    price: Decimal
    currency: str
    price_type: PriceType
    session: Session
    as_of: datetime | None
    as_of_basis: AsOfBasis
    sample_count: int | None = None
    low: Decimal | None = None
    high: Decimal | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.price, Decimal):
            raise InvalidValue("price는 Decimal이어야 합니다")
        check = parse_rate if self.price_type == PriceType.REFERENCE else parse_price
        check(self.price)
        parse_currency(self.currency)
        PriceType(self.price_type), Session(self.session), AsOfBasis(self.as_of_basis)
        if self.as_of_basis == AsOfBasis.OBSERVED:
            if self.as_of is not None:
                raise InvalidValue("observed 시세는 as_of가 없어야 합니다 (추정 시각을 체결 시각처럼 쓰지 않음)")
        elif self.as_of is None or self.as_of.tzinfo is None:
            raise InvalidValue("as_of는 시간대가 있는 시각이어야 합니다")
        for bound in (self.low, self.high):
            if bound is not None:
                check(bound)
        if self.low is not None and self.low > self.price:
            raise InvalidValue("low가 price보다 큽니다")
        if self.high is not None and self.high < self.price:
            raise InvalidValue("high가 price보다 작습니다")
        if self.sample_count is not None and (isinstance(self.sample_count, bool) or self.sample_count < 0):
            raise InvalidValue("sample_count가 올바르지 않습니다")


@dataclass(frozen=True)
class SourceRef:
    """수집 단위: 상품에 매핑된 공급원 외부 ID"""
    source_id: int
    instrument_id: int
    provider: str
    external_id: str
    asset_class: str
    currency: str
    exchange: str | None
    country: str | None
    name: str
    meta: Mapping[str, Any] = field(default_factory=dict)             # 공급원 매핑 메타
    instrument_meta: Mapping[str, Any] = field(default_factory=dict)  # 상품 메타 (edition 등)
    created_at: str = ""


@dataclass(frozen=True)
class FetchResult:
    ref: SourceRef
    quotes: tuple[Quote, ...] = ()
    error: str | None = None     # 시도했으나 실패 (health에 반영)
    skipped: str | None = None   # 시도하지 않음 (휴장·장외·한도 등, 장애 아님)

    @property
    def ok(self) -> bool:
        return self.error is None and self.skipped is None and bool(self.quotes)


@dataclass(frozen=True)
class ProductInfo:
    external_id: str
    name: str
    currency: str
    asset_class: str
    exchange: str | None = None
    country: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)
