"""
분석 서비스 파사드 — 화면의 모델 선택값을 원본 분석 함수(Frozen) 호출로 연결

모델 선택 매핑은 레거시 UI와 동일합니다:
- "flash-lite" (기본·권장) → gemini-3.5-flash-lite
- "flash"      (정밀·고비용) → gemini-3.8-flash
- "qwen"                    → qwen-flash (Qwen API 키 필요)
"""
from __future__ import annotations

from backend.services.analysis_core import (  # noqa: F401 — 원본 그대로 재노출
    QWEN_MODELS,
    analyze_with_gemini,
    generate_newspaper_section,
    _load_factsheet as load_factsheet,
    _save_factsheet as save_factsheet,
)

MODEL_OPTIONS = {
    "flash-lite": {"model": "gemini-3.5-flash-lite", "label": "Gemini 3.5 Flash-Lite (기본 분석·권장)"},
    "flash": {"model": "gemini-3.8-flash", "label": "Gemini 3.8 Flash (정밀 분석·고비용)"},
    "qwen": {"model": "qwen-flash", "label": "Qwen Flash (저비용, 고성능)"},
}
DEFAULT_MODEL_OPTION = "flash-lite"


def resolve_model(option: str | None) -> str:
    return MODEL_OPTIONS.get(option or DEFAULT_MODEL_OPTION, MODEL_OPTIONS[DEFAULT_MODEL_OPTION])["model"]


def available_options(has_qwen_key: bool) -> list[dict]:
    return [{"key": k, **v} for k, v in MODEL_OPTIONS.items() if k != "qwen" or has_qwen_key]


def run_analysis(transcript: str, api_key: str, model_option: str | None, qwen_api_key: str = "") -> tuple[str, str, str, str]:
    """(title, category, analysis, model_name) — 레거시 URL 분석/재분석과 동일한 호출"""
    return analyze_with_gemini(transcript, api_key, force_model=resolve_model(model_option),
                               qwen_api_key=qwen_api_key)
