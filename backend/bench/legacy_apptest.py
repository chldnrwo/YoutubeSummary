"""
레거시 Streamlit 앱 자체 지연 기준선 (외부 API 없음)

Streamlit AppTest로 app.py를 헤드리스 실행하여 상호작용 1회당 서버 측
스크립트 실행 시간(= 리런 비용)을 측정합니다. 외부 API(YouTube, Gemini)는
호출되지 않도록 세션 상태를 미리 채웁니다.

- 격리 디렉터리 data/bench_legacy/ 에 app.py·의존 모듈·DB 사본을 배치
  (app.py는 DB_PATH를 자기 파일 위치 기준으로 계산하므로)
- 측정 항목: 초기 렌더, 메뉴 전환(메뉴별), 사이드바 분석 항목 클릭
- 결과: docs/migration/baseline/legacy_app_latency.json

사용: .venv/Scripts/python -m backend.bench.legacy_apptest --repeat 5
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import statistics
import sys
import time
from pathlib import Path

from backend.tools.legacy_loader import REPO_ROOT

BENCH_DIR = REPO_ROOT / "data" / "bench_legacy"
SRC_DB = REPO_ROOT / "data" / "test" / "insights.db"
SRC_CHROMA = REPO_ROOT / "data" / "test" / "chroma_db"
MODULES = ["app.py", "wiki.py", "retrieval.py", "rag_agent.py", "search_quality_log.py", "insight_pipeline_d.py"]

MENUS = ["📺 구독 피드", "📖 위키", "📈 주식 데이터", "📊 컨센서스 분석", "📰 내 신문", "📋 요약 데이터", "💬 RAG 챗봇", "🔗 URL 분석"]

# 만료일을 먼 미래로 둔 가짜 자격증명 → Credentials.valid == True (네트워크 호출 없음)
FAKE_CREDS = json.dumps({
    "token": "bench-token", "refresh_token": "bench-refresh",
    "client_id": "bench.apps.googleusercontent.com", "client_secret": "bench",
    "token_uri": "https://oauth2.googleapis.com/token",
    "scopes": ["https://www.googleapis.com/auth/youtube.readonly"],
    "expiry": "2099-01-01T00:00:00Z",
})


def prepare(fresh: bool, src_db: Path = SRC_DB, src_chroma: Path = SRC_CHROMA) -> None:
    BENCH_DIR.mkdir(parents=True, exist_ok=True)
    for m in MODULES:
        shutil.copy2(REPO_ROOT / m, BENCH_DIR / m)
    (BENCH_DIR / "config.json").write_text(json.dumps({"GOOGLE_API_KEY": "", "QWEN_API_KEY": ""}), encoding="utf-8")
    db = BENCH_DIR / "insights.db"
    if fresh or not db.exists():
        src = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True)
        dst = sqlite3.connect(db)
        src.backup(dst)
        dst.close(); src.close()
    if fresh or not (BENCH_DIR / "chroma_db").exists():
        shutil.copytree(src_chroma, BENCH_DIR / "chroma_db", dirs_exist_ok=True)


def _sample_videos(n: int = 60) -> list[dict]:
    """구독 피드 웜 캐시용 샘플 (DB의 실제 영상 메타데이터 사용, 썸네일 URL만 구성)"""
    conn = sqlite3.connect(f"file:{BENCH_DIR / 'insights.db'}?mode=ro", uri=True)
    rows = conn.execute("SELECT video_id, title, channel_title FROM insights ORDER BY id DESC LIMIT ?", (n,)).fetchall()
    conn.close()
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    return [{"video_id": v, "title": t or "", "channel_title": c or "", "published_at": now,
             "thumbnail": f"https://i.ytimg.com/vi/{v}/hqdefault.jpg"} for v, t, c in rows]


def _new_app():
    from streamlit.testing.v1 import AppTest
    at = AppTest.from_file(str(BENCH_DIR / "app.py"), default_timeout=120)
    at.session_state["user_credentials"] = FAKE_CREDS
    at.session_state["user_info"] = {"user_id": 1, "channel_id": "bench", "name": "bench", "profile_image": ""}
    at.session_state["subscription_videos"] = _sample_videos()
    return at


def _timed(fn) -> float:
    t0 = time.perf_counter()
    fn()
    return (time.perf_counter() - t0) * 1000.0


def _stats(xs: list[float]) -> dict:
    xs = sorted(xs)
    p95 = xs[min(len(xs) - 1, int(round(0.95 * (len(xs) - 1))))]
    return {"n": len(xs), "p50_ms": round(statistics.median(xs), 1), "p95_ms": round(p95, 1),
            "min_ms": round(xs[0], 1), "max_ms": round(xs[-1], 1)}


def run(repeat: int) -> dict:
    os.chdir(BENCH_DIR)  # chroma_db 상대 경로 기준
    sys.path.insert(0, str(BENCH_DIR))
    initial, menu_times, sidebar = [], {m: [] for m in MENUS}, []
    errors: list[str] = []
    for _ in range(repeat):
        at = _new_app()
        initial.append(_timed(lambda: at.run()))
        if at.exception:
            errors.append(f"initial: {at.exception[0].message}")
            continue
        # 사이드바 분석 항목 클릭 (RAG 메뉴 진입 전에는 사이드바가 분석 목록을 표시)
        view_btns = [b for b in at.sidebar.button if "view_" in (b.key or "")]
        if view_btns:
            btn = view_btns[0]
            sidebar.append(_timed(lambda: btn.click().run()))
            # 상세 화면 닫기 (홈 버튼)
            at.sidebar.button(key="home_btn").click().run()
        for menu in MENUS:
            radio = at.radio[0]
            menu_times[menu].append(_timed(lambda: radio.set_value(menu).run()))
            if at.exception:
                errors.append(f"{menu}: {at.exception[0].message}")
    return {
        "measured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "method": "streamlit.testing AppTest, 외부 API 미호출, 서버 측 스크립트 실행 시간",
        "dataset": {"insights": 3736, "users": 1},
        "initial_render": _stats(initial),
        "menu_switch": {m: _stats(v) for m, v in menu_times.items() if v},
        "menu_switch_all": _stats([x for v in menu_times.values() for x in v]),
        "sidebar_item_click": _stats(sidebar) if sidebar else None,
        "errors": errors[:20],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=5)
    ap.add_argument("--fresh", action="store_true")
    ap.add_argument("--migrate", action="store_true", help="벤치 DB에 backend 마이그레이션(인덱스) 적용")
    ap.add_argument("--out", default="legacy_app_latency.json")
    ap.add_argument("--src-db", type=Path, default=SRC_DB, help="복사 원본 DB (예: 신규 시스템이 쓴 사본 → 데이터 호환 확인)")
    ap.add_argument("--src-chroma", type=Path, default=SRC_CHROMA)
    args = ap.parse_args()
    prepare(args.fresh, args.src_db, args.src_chroma)
    if args.migrate:
        from backend.core.migrations import migrate
        migrate(BENCH_DIR / "insights.db")
    result = run(args.repeat)
    result["migrated"] = args.migrate
    out = REPO_ROOT / "docs" / "migration" / "baseline" / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
