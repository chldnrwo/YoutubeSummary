"""
외부 API mock 어댑터 (LLM_MODE=mock)

Frozen 함수 본문은 그대로 두고, SDK 진입점만 교체합니다.
- google.genai.Client                 → 분석(_call_gemini): 고정 A+ 리포트 fixture 반환
- google.generativeai.GenerativeModel → RAG 질의 분석/리랭크/답변, 위키 추출, 신문 섹션
- google.generativeai.embed_content   → 결정적 해시 임베딩 (3072차원, Chroma 컬렉션과 동일)
- google.generativeai.configure       → no-op
- transcript_core.YouTubeTranscriptApi → 고정 자막

MOCK_LLM_LATENCY_MS 환경변수로 외부 지연을 모사할 수 있습니다 (기본 0 — 앱 자체 지연 측정용).
호출 기록은 CALLS 리스트에 남아 테스트에서 호출 횟수·요청 내용을 검증합니다.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_REPORT = REPO_ROOT / "tests" / "results" / "E3_ALSANGMU_35_flash_lite_generated_report.md"
EMBED_DIM = 3072

CALLS: list[dict] = []
_lock = threading.Lock()
_installed = False


def _latency() -> None:
    ms = int(os.environ.get("MOCK_LLM_LATENCY_MS", "0") or 0)
    if ms > 0:
        time.sleep(ms / 1000)


def _record(kind: str, **kw) -> None:
    with _lock:
        CALLS.append({"kind": kind, **kw})


def reset_calls() -> None:
    with _lock:
        CALLS.clear()


def count(kind: str) -> int:
    with _lock:
        return sum(1 for c in CALLS if c["kind"] == kind)


def fixture_report() -> str:
    return FIXTURE_REPORT.read_text(encoding="utf-8")


# ---------------------------------------------------------------- google.genai (신규 SDK)
class _FakeModels:
    def generate_content(self, model, contents, config=None):
        _latency()
        _record("genai.generate_content", model=model, contents=contents,
                system_instruction=getattr(config, "system_instruction", None))
        text = fixture_report()
        usage = SimpleNamespace(prompt_token_count=len(str(contents)) // 2, candidates_token_count=len(text) // 2,
                                thoughts_token_count=0, total_token_count=0)
        return SimpleNamespace(text=text, usage_metadata=usage,
                               candidates=[SimpleNamespace(finish_reason="STOP")])


class FakeGenaiClient:
    def __init__(self, api_key=None, **_):
        self.api_key = api_key
        self.models = _FakeModels()


# ---------------------------------------------------------------- google.generativeai (구 SDK)
def _mock_text_for(model_name: str, prompt: str, system_instruction: str | None) -> str:
    si = system_instruction or ""
    if "검색 전략" in prompt or "query_type" in prompt:
        return json.dumps({"query_type": "semantic", "search_strategies": ["keyword", "vector"]})
    if "리랭커" in prompt:
        n = len(re.findall(r"^ID: \d+$", prompt, re.M))
        return json.dumps([{"id": i, "score": max(0, 10 - i)} for i in range(n)])
    if "엔터티" in prompt and "주장" in prompt:
        return json.dumps({"entities": [], "claims": [], "relations": []}, ensure_ascii=False)
    if "기사" in prompt or "편집장" in si:
        return "## 목업 섹션 기사\n\n목업 본문입니다."
    return "목업 답변입니다. 제공된 지식베이스 문서를 바탕으로 정리했습니다."


class FakeGenerativeModel:
    def __init__(self, model_name=None, generation_config=None, system_instruction=None, **_):
        self.model_name = model_name
        self.system_instruction = system_instruction

    def generate_content(self, prompt, stream=False, **_):
        _latency()
        text = _mock_text_for(self.model_name or "", str(prompt), self.system_instruction)
        _record("generativeai.generate_content", model=self.model_name, prompt=str(prompt)[:2000], stream=stream)
        if stream:
            chunks = [text[i:i + 20] for i in range(0, len(text), 20)] or [""]
            return iter([SimpleNamespace(text=c) for c in chunks])
        return SimpleNamespace(text=text)


def fake_embed_content(model=None, content="", task_type=None, **_):
    _latency()
    _record("generativeai.embed_content", model=model, task_type=task_type)
    seed = hashlib.sha256(str(content).encode("utf-8")).digest()
    vec = []
    while len(vec) < EMBED_DIM:
        seed = hashlib.sha256(seed).digest()
        vec.extend((b - 127.5) / 127.5 for b in seed)
    vec = vec[:EMBED_DIM]
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return {"embedding": [v / norm for v in vec]}


# ---------------------------------------------------------------- 자막
class FakeTranscriptApi:
    def __init__(self, *_, **__):
        pass

    def list(self, video_id):
        _record("transcript.list", video_id=video_id)
        entry = SimpleNamespace(text=f"목업 자막 {video_id}. 반도체와 금리에 대한 이야기입니다.")
        t = SimpleNamespace(is_generated=False, language_code="ko", language="Korean",
                            fetch=lambda: [entry])
        return [t]


def install() -> None:
    """프로세스 전역 SDK 진입점을 mock으로 교체 (멱등)"""
    global _installed
    if _installed:
        return
    import google.genai as new_sdk
    import google.generativeai as old_sdk

    new_sdk.Client = FakeGenaiClient
    old_sdk.GenerativeModel = FakeGenerativeModel
    old_sdk.embed_content = fake_embed_content
    old_sdk.configure = lambda *a, **k: None

    from backend.services import transcript_core
    transcript_core.YouTubeTranscriptApi = FakeTranscriptApi
    transcript_core._get_proxy_config = lambda: None
    _installed = True


def install_if_configured() -> bool:
    from backend.core.config import get_settings

    if get_settings().llm_mode == "mock":
        install()
        return True
    return False
