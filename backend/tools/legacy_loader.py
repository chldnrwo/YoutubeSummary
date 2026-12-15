"""
레거시 app.py 함수 로더

app.py는 import 시점에 Streamlit 페이지 설정·쿠키 매니저 등 UI 코드를 실행하므로
직접 import할 수 없습니다. 이 모듈은 app.py를 AST로 파싱하여 지정한 최상위
함수/상수 정의만 별도 네임스페이스에서 실행해 반환합니다.

용도:
- 마이그레이션 전 기준선(성능·품질) 측정 시 원본 로직을 그대로 호출
- Frozen 영역 동일성 검사(check_frozen)에서 원본 소스 추출
"""
from __future__ import annotations

import ast
import json
import re
import sqlite3
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[2]
LEGACY_APP_PATH = REPO_ROOT / "app.py"


def read_legacy_source(path: Path = LEGACY_APP_PATH) -> str:
    return path.read_text(encoding="utf-8")


def _node_names(node: ast.stmt) -> list[str]:
    """최상위 노드가 정의하는 이름 목록을 반환합니다."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return [node.name]
    if isinstance(node, ast.Assign):
        return [t.id for t in node.targets if isinstance(t, ast.Name)]
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        return [node.target.id]
    return []


def extract_top_level_sources(names: list[str], path: Path = LEGACY_APP_PATH) -> dict[str, str]:
    """지정한 최상위 정의의 원본 소스 문자열을 반환합니다 (마지막 정의 우선)."""
    src = read_legacy_source(path)
    tree = ast.parse(src)
    result: dict[str, str] = {}
    for node in tree.body:
        for n in _node_names(node):
            if n in names:
                result[n] = ast.get_source_segment(src, node)
    missing = set(names) - set(result)
    if missing:
        raise KeyError(f"app.py에서 정의를 찾을 수 없습니다: {sorted(missing)}")
    return result


def load_legacy(names: list[str], db_path: Path, config_path: Path | None = None,
                extra_globals: dict | None = None, path: Path = LEGACY_APP_PATH) -> SimpleNamespace:
    """
    app.py의 지정 정의를 실행한 네임스페이스를 반환합니다.
    DB_PATH / CONFIG_PATH는 테스트용 경로로 대체됩니다.
    """
    import google.generativeai as genai  # 레거시 전역 SDK (원본과 동일)
    import chromadb
    from youtube_transcript_api import YouTubeTranscriptApi
    from youtube_transcript_api.proxies import WebshareProxyConfig

    g: dict = {
        "__name__": "legacy_app",
        "__file__": str(path),
        "re": re, "json": json, "sys": sys, "sqlite3": sqlite3, "threading": threading,
        "datetime": datetime, "timedelta": timedelta, "Path": Path,
        "genai": genai, "chromadb": chromadb,
        "YouTubeTranscriptApi": YouTubeTranscriptApi,
        "WebshareProxyConfig": WebshareProxyConfig,
        "DB_PATH": Path(db_path),
        "CONFIG_PATH": Path(config_path) if config_path else REPO_ROOT / "config.json",
        "_last_transcript_request_time": 0,
        "_transcript_request_lock": threading.Lock(),
    }
    if extra_globals:
        g.update(extra_globals)

    sources = extract_top_level_sources(names, path)
    # 원본 파일 순서대로 실행 (상수 → 함수 의존 순서 보장)
    src = read_legacy_source(path)
    tree = ast.parse(src)
    for node in tree.body:
        if any(n in sources for n in _node_names(node)):
            code = compile(ast.Module(body=[node], type_ignores=[]), str(path), "exec")
            exec(code, g)
    return SimpleNamespace(**{k: g[k] for k in names}, _globals=g)


# 분석 파이프라인 핵심 정의 (Frozen 대상과 동일)
ANALYSIS_NAMES = [
    "A_PLUS_SYSTEM_PROMPT_V2",
    "QWEN_MODELS",
    "_call_gemini",
    "_call_qwen",
    "_parse_analysis_response",
    "_normalize_pipeline_mode",
    "analyze_with_gemini",
]


def _cli() -> None:
    names = sys.argv[1:] or ANALYSIS_NAMES
    for name, s in extract_top_level_sources(names).items():
        print(f"{name}: {len(s)} chars")


if __name__ == "__main__":
    _cli()
