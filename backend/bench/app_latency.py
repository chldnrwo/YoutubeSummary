"""
신규 스택 앱 자체 지연 측정 (mock 모드: 외부 API 호출 없음)

사용 예:
    python -m backend.bench.app_latency --db <사본 insights.db> --chroma <사본 chroma_db> --repeat 20

- 실제 uvicorn 서버(HTTP·gzip 포함)를 띄우고, 화면별로 프론트가 처음 요청하는 API를 **병렬로** 호출합니다.
  화면 지연 = 그 화면 요청들 중 가장 늦은 응답 (브라우저의 병렬 fetch와 같음).
- 메뉴 재방문은 TanStack Query 캐시(staleTime 30s)로 네트워크 0회 → 서버 지연 없음 (프론트 렌더 시간만, 별도 기록)
- URL 분석 제출: POST /api/analysis 응답 시간 (작업 등록만, UI 블로킹 = 이 시간)
- 운영 원본 경로는 config 가드가 차단합니다.
"""
from __future__ import annotations

import argparse
import json
import socket
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from backend.tools.legacy_loader import REPO_ROOT

PAGES: dict[str, list[str]] = {
    # 앱 첫 진입(로그인 후): 공통 레이아웃 + 첫 화면(URL 분석)
    "initial": ["/api/auth/me", "/api/insights/counts", "/api/insights?bucket=today&limit=200",
                "/api/analysis/models", "/api/settings/factsheet"],
    "sidebar_item": ["/api/insights/{insight_id}"],
    "feed(cached)": ["/api/feed?days=7"],
    "wiki": ["/api/wiki/entities?period=30d"],
    "wiki_claims": ["/api/wiki/claim-channels", "/api/wiki/claims?period=30d"],
    "wiki_channels": ["/api/wiki/channels"],
    "wiki_admin": ["/api/wiki/stats", "/api/wiki/entities?period=all&limit=200"],
    "wiki_entity": ["/api/wiki/entities/{entity_id}"],
    "stocks": ["/api/stocks?type=DAILY", "/api/stock-groups?type=DAILY", "/api/stocks/{stock_id}/prices?limit=50"],
    "consensus": ["/api/stocks?type=CONSENSUS", "/api/stock-groups?type=CONSENSUS", "/api/consensus/summary"],
    "newspapers": ["/api/newspapers"],
    "summary": ["/api/summary?days=3"],
    "rag": ["/api/rag/sessions"],
}
ORIGIN = "http://localhost:5173"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _pct(vals: list[float], p: float) -> float:
    vals = sorted(vals)
    k = min(len(vals) - 1, max(0, round(p / 100 * len(vals) + 0.5) - 1))
    return vals[k]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--chroma", required=True)
    ap.add_argument("--repeat", type=int, default=20)
    ap.add_argument("--users", type=int, default=5, help="동시 사용자 수 (각자 세션으로 전체 화면 순회)")
    ap.add_argument("--out", default=str(REPO_ROOT / "docs" / "migration" / "baseline" / "new_app_latency.json"))
    args = ap.parse_args()

    import uvicorn

    from backend.api.main import create_app
    from backend.core.config import build_settings

    cfg = Path(args.db).with_name("bench_config.json")
    cfg.write_text("{}", encoding="utf-8")  # 실제 키를 읽지 않음 (mock)
    settings = build_settings({"APP_ENV": "dev", "INSIGHT_DB_PATH": args.db, "CHROMA_PATH": args.chroma,
                               "INSIGHT_CONFIG_PATH": str(cfg), "LLM_MODE": "mock", "DEV_LOGIN": "1",
                               "PUBLIC_ORIGIN": ORIGIN})
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(create_app(settings), host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=server.run, daemon=True)
    t_boot = time.perf_counter()
    th.start()
    base = f"http://127.0.0.1:{port}"
    while not server.started:
        time.sleep(0.05)
    boot_ms = (time.perf_counter() - t_boot) * 1000

    client = httpx.Client(base_url=base, headers={"Accept-Encoding": "gzip"}, timeout=30)
    client.get("/api/auth/me")
    h = {"Origin": ORIGIN, "X-CSRF-Token": client.cookies.get("csrf_token", "")}
    assert client.post("/api/auth/dev-login", json={"user_id": 1}, headers=h).status_code == 200
    h["X-CSRF-Token"] = client.cookies.get("csrf_token", "")

    # 경로 파라미터: 실제 데이터에서 선택
    ids = {
        "insight_id": client.get("/api/insights?bucket=past&limit=1").json()["items"][0]["id"],
        "entity_id": client.get("/api/wiki/entities?period=30d").json()["items"][0]["id"],
        "stock_id": client.get("/api/stocks?type=DAILY").json()["items"][0]["id"],
    }

    pool = ThreadPoolExecutor(max_workers=6)  # 브라우저 동일 출처 동시 연결 수

    def timed(url: str) -> tuple[float, int, int]:
        t0 = time.perf_counter()
        r = client.get(url)
        return (time.perf_counter() - t0) * 1000, r.status_code, len(r.content)

    results: dict = {"boot_ms": round(boot_ms), "pages": {}, "endpoints": {}}
    ep_times: dict[str, list[float]] = {}
    for name, urls in PAGES.items():
        urls = [u.format(**ids) for u in urls]
        for u in urls:  # 워밍업 1회 (프로세스 첫 import·SQLite 페이지 캐시)
            timed(u)
        page_times = []
        for _ in range(args.repeat):
            t0 = time.perf_counter()
            outs = list(pool.map(timed, urls))
            page_times.append((time.perf_counter() - t0) * 1000)
            for u, (ms, code, _) in zip(urls, outs):
                assert code == 200, (u, code)
                ep_times.setdefault(u, []).append(ms)
        results["pages"][name] = {"p50": round(statistics.median(page_times), 1), "p95": round(_pct(page_times, 95), 1)}
    for u, ts in ep_times.items():
        results["endpoints"][u] = {"p50": round(statistics.median(ts), 1), "p95": round(_pct(ts, 95), 1)}

    # ETag 재검증(304): 같은 화면 재요청 시
    url = "/api/insights?bucket=today&limit=200"
    etag = client.get(url).headers.get("etag")
    ts = []
    for _ in range(args.repeat):
        t0 = time.perf_counter()
        r = client.get(url, headers={"If-None-Match": etag})
        ts.append((time.perf_counter() - t0) * 1000)
    results["etag_304"] = {"status": r.status_code, "p50": round(statistics.median(ts), 1)}

    # URL 분석 제출 (작업 등록만. Worker 미실행)
    ts = []
    for i in range(args.repeat):
        t0 = time.perf_counter()
        r = client.post("/api/analysis", json={"url": f"https://www.youtube.com/watch?v=bench{i:07d}"}, headers=h)
        ts.append((time.perf_counter() - t0) * 1000)
        assert r.status_code == 200, r.text
    results["submit_analysis"] = {"p50": round(statistics.median(ts), 1), "p95": round(_pct(ts, 95), 1)}

    # 동시 사용자: 각자 로그인한 세션으로 전체 화면을 순회 (+ 분석 제출), 오류 0건이어야 함
    def user_loop(n: int) -> tuple[list[float], list[str]]:
        c = httpx.Client(base_url=base, headers={"Accept-Encoding": "gzip"}, timeout=30)
        c.get("/api/auth/me")
        hh = {"Origin": ORIGIN, "X-CSRF-Token": c.cookies.get("csrf_token", "")}
        c.post("/api/auth/dev-login", json={"user_id": 1}, headers=hh)
        hh["X-CSRF-Token"] = c.cookies.get("csrf_token", "")
        lat, errs = [], []
        for rnd in range(5):
            for urls in PAGES.values():
                for u in urls:
                    t0 = time.perf_counter()
                    r = c.get(u.format(**ids))
                    lat.append((time.perf_counter() - t0) * 1000)
                    if r.status_code != 200:
                        errs.append(f"{u} {r.status_code}")
            r = c.post("/api/analysis", json={"url": f"https://www.youtube.com/watch?v=u{n:02d}r{rnd:02d}xxxxx"}, headers=hh)
            if r.status_code != 200:
                errs.append(f"submit {r.status_code}")
        return lat, errs

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=args.users) as ex:
        outs = list(ex.map(user_loop, range(args.users)))
    lat = [x for o in outs for x in o[0]]
    errs = [x for o in outs for x in o[1]]
    results["concurrent_users"] = {"users": args.users, "requests": len(lat) + 5 * args.users, "errors": len(errs),
                                   "error_samples": errs[:5], "p50": round(statistics.median(lat), 1),
                                   "p95": round(_pct(lat, 95), 1), "wall_s": round(time.perf_counter() - t0, 1)}

    server.should_exit = True
    th.join(timeout=10)
    Path(args.out).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in results.items() if k != "endpoints"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
