"""
app.py(main 브랜치 원본)의 비UI 정의를 서비스 모듈로 **바이트 동일하게** 옮기는 생성기

- 원본은 `git show main:app.py`에서 읽습니다 (작업 브랜치의 app.py 변경과 무관).
- 각 모듈은 [헤더(임포트·경로 전역)] + [원본 정의 소스]로 구성됩니다.
- 원본 함수가 참조하는 전역(DB_PATH, CONFIG_PATH 등)은 헤더에서 설정값으로 바인딩합니다.
- 생성 후 `python -m backend.tools.check_frozen`이 동일성을 검증합니다.

실행: python -m backend.tools.gen_verbatim
"""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICES = REPO_ROOT / "backend" / "services"

GENERATED_MARK = "# --- 이하 원본(app.py @ main) 바이트 동일 구간: 직접 수정 금지, gen_verbatim으로 재생성 ---"

_COMMON = '''# 자동 생성 파일: backend/tools/gen_verbatim.py
# 원본 로직 보존(ADR-002/ADR-008). 헤더 이후 정의는 app.py(main)와 바이트 동일해야 합니다.
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime, timedelta

from backend.core.config import get_settings

_settings = get_settings()
DB_PATH = _settings.db_path
CONFIG_PATH = _settings.config_path
'''

MODULES: dict[str, dict] = {
    "analysis_core.py": {
        "doc": "Gemini/Qwen 분석 파이프라인 핵심 (Frozen): 프롬프트, 호출, 응답 파싱, 신문 생성",
        "imports": "import google.generativeai as genai  # 신문 생성(구 SDK) — 원본과 동일\n",
        "names": [
            "DEFAULT_KEY_FIGURES_FACTSHEET", "_load_factsheet", "_save_factsheet",
            "A_PLUS_SYSTEM_PROMPT_V2", "_build_system_instruction", "SYSTEM_INSTRUCTION_NEWSPAPER",
            "_call_gemini", "_call_qwen", "_parse_analysis_response", "QWEN_MODELS",
            "_normalize_pipeline_mode", "analyze_with_gemini", "generate_newspaper_section",
        ],
    },
    "transcript_core.py": {
        "doc": "YouTube 자막 추출 (Frozen): 캐시 → 쓰로틀링 → 프록시 → 백오프",
        "imports": "from youtube_transcript_api import YouTubeTranscriptApi\nfrom youtube_transcript_api.proxies import WebshareProxyConfig\n",
        "names": [
            "extract_video_id", "_last_transcript_request_time", "_transcript_request_lock",
            "_get_proxy_config", "_get_cached_transcript", "get_transcript",
        ],
    },
    "market_fetch_core.py": {
        "doc": "네이버 금융·KRX·WiseReport 수집 (원본 보존)",
        "imports": "import requests\n",
        "names": [
            "fetch_consensus_data", "_krx_stock_list", "load_krx_stock_list", "search_stocks",
            "fetch_naver_stock_name", "fetch_naver_daily_prices", "fetch_naver_market_cap", "fetch_stock_data",
        ],
    },
    "youtube_core.py": {
        "doc": "YouTube Data API 조회 (원본 보존)",
        "imports": "from google_auth_oauthlib.flow import Flow\n\nCLIENT_SECRET_PATH = _settings.config_path.parent / 'client_secret.json'\n",
        "names": ["SCOPES", "get_oauth_flow", "get_subscriptions", "get_recent_videos"],
    },
}


def main_source(path: str = "app.py") -> str:
    return subprocess.run(["git", "show", f"main:{path}"], cwd=REPO_ROOT, capture_output=True,
                          check=True).stdout.decode("utf-8")


def _defined_names(node: ast.stmt) -> list[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    return []


def extract(src: str, names: list[str]) -> dict[str, str]:
    tree = ast.parse(src)
    out: dict[str, str] = {}
    for node in tree.body:
        for n in _defined_names(node):
            if n in names:
                out[n] = ast.get_source_segment(src, node).replace("\r\n", "\n")
    missing = set(names) - set(out)
    if missing:
        raise KeyError(f"원본에서 찾을 수 없음: {sorted(missing)}")
    return out


def generate() -> list[Path]:
    src = main_source()
    written = []
    for fname, spec in MODULES.items():
        defs = extract(src, spec["names"])
        # 원본 파일 내 등장 순서 유지
        order = [n for node in ast.parse(src).body for n in _defined_names(node) if n in defs]
        seen, body = set(), []
        for n in order:
            if n not in seen:
                seen.add(n)
                body.append(defs[n])
        text = f'"""{spec["doc"]}"""\n' + _COMMON + spec["imports"] + "\n\n" + GENERATED_MARK + "\n\n" + "\n\n\n".join(body) + "\n"
        p = SERVICES / fname
        p.write_text(text, encoding="utf-8", newline="\n")
        written.append(p)
    return written


if __name__ == "__main__":
    for p in generate():
        print(f"[GEN] {p.relative_to(REPO_ROOT)}")
