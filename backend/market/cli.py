"""시세 수집 CLI — 실연동 확인용. 출력에는 인증정보·토큰을 절대 넣지 않는다 (허용 필드만 출력).

    python -m backend.market.cli status                 # 설정 여부(값은 출력하지 않음)
    python -m backend.market.cli check kis --live       # KIS 실연동 확인 (국내 1·ETF 1·미국 1)
    python -m backend.market.cli check upbit --live
    python -m backend.market.cli check frankfurter --live
    python -m backend.market.cli check cardmochi --live  # 월 호출 1회·세트 읽기 1회 소모

check 전용 DB는 MARKET_STATE_DIR/cli_check.db 이며 운영 DB를 건드리지 않는다.
KIS 인증정보가 필요한 check는 사용자가 자기 터미널에서 직접 실행한다(AI 세션에 키를 넘기지 않기 위해).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from backend.core.migrations import migrate
from backend.market import calendars, kis_token
from backend.market.models import utcnow
from backend.market.providers import PROVIDERS, kis
from backend.market.redact import mask

SAMPLES = {"domestic": "005930", "etf": "069500", "us": ("AAPL", "NAS", "XNAS")}
DOMESTIC_FIELDS = ("stck_prpr", "stck_sdpr", "stck_oprc", "stck_hgpr", "stck_lwpr", "prdy_vrss", "prdy_ctrt", "acml_vol")
OVERSEAS_FIELDS = ("rsym", "last", "base", "open", "high", "low", "sign", "diff", "rate", "tvol")


def _db() -> Path:
    p = kis_token.state_dir() / "cli_check.db"
    migrate(p)
    return p


def _show(title: str, data: dict, fields: tuple[str, ...]) -> None:
    out = data.get("output") or {}
    print(f"  [{title}] rt_cd={data.get('rt_cd')} msg_cd={data.get('msg_cd')}")
    for f in fields:
        if f in out:
            print(f"    {f} = {out[f]}")
    print(f"    (응답 필드 이름: {', '.join(sorted(out))})")   # 시각 필드 존재 여부 확인용 — 값은 출력하지 않음


def check_kis() -> int:
    try:
        cfg = kis_token.load_config()
    except kis_token.KisConfigError as e:
        print(f"설정 오류: {e}")
        return 2
    if cfg is None:
        print("KIS_APP_KEY / KIS_APP_SECRET 환경변수가 설정되어 있지 않습니다 (값은 이 터미널에서만 설정하세요).")
        return 2
    db = _db()
    now = utcnow()
    print(f"KIS env={cfg.env} host={cfg.base_url.removeprefix('https://')}")
    print(f"현재 시장 상태: KRX={calendars.market_state('XKRX', now)} NYSE={calendars.market_state('XNYS', now)}")
    ok = True
    try:
        _show("국내 주식 005930", kis.get(db, cfg, kis.DOMESTIC_PRICE, "FHKST01010100",
                                       {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": SAMPLES["domestic"]}), DOMESTIC_FIELDS)
        _show("국내 ETF 069500", kis.get(db, cfg, kis.DOMESTIC_PRICE, "FHKST01010100",
                                       {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": SAMPLES["etf"]}), DOMESTIC_FIELDS)
        sym, excd, _ = SAMPLES["us"]
        _show(f"미국 {sym}({excd})", kis.get(db, cfg, kis.OVERSEAS_PRICE, "HHDFS00000300",
                                           {"AUTH": "", "EXCD": excd, "SYMB": sym}), OVERSEAS_FIELDS)
    except Exception as e:   # 인증정보가 섞이지 않게 마스킹된 메시지만
        print(f"  실패: {type(e).__name__}: {mask(e)}")
        ok = False
    print(f"토큰: {kis_token.token_status()}")        # 만료 시각만
    print("RESULT:", "OK" if ok else "FAIL")
    return 0 if ok else 1


def check_simple(name: str) -> int:
    from backend.market import engine, store
    db = _db()
    cls, cur, ext = {"upbit": ("CRYPTO", "KRW", "KRW-BTC"), "frankfurter": ("FX", "KRW", "USD/KRW")}[name]
    iid = store.create_instrument(db, asset_class=cls, name=ext, currency=cur)
    try:
        store.add_source(db, iid, name, ext)
    except Exception:
        pass
    s = engine.collect(db, name)
    print(f"{name}: ok={s.ok} failed={s.failed} skipped={s.skipped} errors={s.errors}")
    return 0 if s.ok else 1


def check_cardmochi() -> int:
    """/meta 1회 + /sealed 1회(월 호출 1회·세트 읽기 1회 소모). 키는 출력하지 않는다."""
    import collections
    import os

    from backend.market import http, ratelimit
    from backend.market.providers import cardmochi
    if not os.environ.get("CARDMOCHI_API_KEY"):
        print("CARDMOCHI_API_KEY 환경변수가 설정되어 있지 않습니다 (값은 이 터미널에서만 설정하세요).")
        return 2
    db = _db()
    try:
        print("published:", cardmochi._published(db))
        res = http.request_json("GET", cardmochi.BASE + "/sealed", db=db, hosts=cardmochi.HOSTS, bucket=ratelimit.CARDMOCHI,
                                also=(ratelimit.CARDMOCHI_SET,), check=cardmochi._check, params={"game": "pokemon"},
                                headers={"Authorization": f"Bearer {os.environ['CARDMOCHI_API_KEY']}"})
        items = res.data.get("data") or []
        print(f"상품 수: {len(items)}  sealedKind: {dict(collections.Counter(i.get('sealedKind') for i in items))}")
        print(f"language 값: {dict(collections.Counter(str(i.get('language')) for i in items))}")
        with_jp = [i for i in items if (i.get('price') or {}).get('jp')]
        print(f"일본 가격 있는 상품: {len(with_jp)}")
        for i in with_jp[:8]:
            jp = i["price"]["jp"]
            print(f"  {i.get('id')} | {(i.get('name') or {}).get('ja')} | {i.get('sealedKind')} | {jp.get('value')} {jp.get('currency')} | {jp.get('confidence')} | {jp.get('date')}")
        print("응답 헤더 한도:", {k: v for k, v in res.headers.items() if k.lower().startswith("x-ratelimit")})
        print("RESULT: OK")
        return 0
    except Exception as e:
        print(f"  실패: {type(e).__name__}: {mask(e)}")
        print("RESULT: FAIL")
        return 1


def status() -> int:
    for var in ("KIS_APP_KEY", "KIS_APP_SECRET", "KIS_ENV", "CARDMOCHI_API_KEY", "MARKET_STATE_DIR"):
        v = os.environ.get(var)
        print(f"{var}: {'설정됨' if v else '없음'}" + (f" ({v})" if var == "KIS_ENV" and v else ""))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m backend.market.cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    c = sub.add_parser("check")
    c.add_argument("provider", choices=["kis", "upbit", "frankfurter", "cardmochi"])
    c.add_argument("--live", action="store_true", help="실제 네트워크 호출 (없으면 호출하지 않음)")
    a = ap.parse_args(argv)
    if a.cmd == "status":
        return status()
    if not a.live:
        print("--live 없이 실행하면 네트워크 호출을 하지 않습니다. 실연동 확인은 --live를 붙이세요.")
        return 0
    if a.provider == "kis":
        return check_kis()
    return check_cardmochi() if a.provider == "cardmochi" else check_simple(a.provider)


if __name__ == "__main__":
    sys.exit(main())
