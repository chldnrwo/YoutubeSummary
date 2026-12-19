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
REEL_FIXTURE = """# 목업 릴스: 프롬프트 한 줄로 회의록 정리

## 1. 가치 판정
**[실전 추천]** 화면에 프롬프트 원문이 공개되어 바로 재현할 수 있습니다.

## 2. 핵심 3줄 요약
1. 회의 녹취를 LLM에 넣어 액션 아이템만 추출합니다.
2. 역할·출력 형식을 먼저 지정하면 품질이 안정됩니다.
3. 결과는 표로 받아 바로 공유합니다.

## 3. 등장한 툴·모델·URL·프롬프트
- 도구: 목업 AI 챗봇
```
당신은 회의록 정리 전문가입니다. 아래 녹취에서 액션 아이템을 표로 정리하세요.
```

## 4. 현실적 제약
- 무료 플랜은 긴 녹취에 제한이 있을 수 있습니다.

## 5. 실제 활용 아이디어
1. 주간 회의 정리 자동화
2. 고객 인터뷰 요약
"""


class _FakeFiles:
    _seq = 0

    def upload(self, file, config=None):
        _FakeFiles._seq += 1
        _record("genai.files.upload", path=str(file))
        return SimpleNamespace(name=f"files/mock-{_FakeFiles._seq}", state=SimpleNamespace(name="ACTIVE"))

    def get(self, name, config=None):
        return SimpleNamespace(name=name, state=SimpleNamespace(name="ACTIVE"))

    def delete(self, name, config=None):
        _record("genai.files.delete", name=name)


class _FakeModels:
    def count_tokens(self, model, contents, config=None):
        _latency()
        _record("genai.count_tokens", model=model, with_system=getattr(config, "system_instruction", None) is not None)
        return SimpleNamespace(total_tokens=int(os.environ.get("MOCK_REEL_TOKENS", "9000")))

    def generate_content(self, model, contents, config=None):
        _latency()
        _record("genai.generate_content", model=model, contents=contents,
                system_instruction=getattr(config, "system_instruction", None))
        if "[캡션]" in str(contents):
            usage = SimpleNamespace(prompt_token_count=int(os.environ.get("MOCK_REEL_TOKENS", "9000")),
                                    candidates_token_count=len(REEL_FIXTURE) // 2, thoughts_token_count=0,
                                    total_token_count=0)
            return SimpleNamespace(text=REEL_FIXTURE, usage_metadata=usage,
                                   candidates=[SimpleNamespace(finish_reason="STOP")])
        text = fixture_report()
        usage = SimpleNamespace(prompt_token_count=len(str(contents)) // 2, candidates_token_count=len(text) // 2,
                                thoughts_token_count=0, total_token_count=0)
        return SimpleNamespace(text=text, usage_metadata=usage,
                               candidates=[SimpleNamespace(finish_reason="STOP")])


class FakeGenaiClient:
    def __init__(self, api_key=None, **_):
        self.api_key = api_key
        self.models = _FakeModels()
        self.files = _FakeFiles()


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


# ---------------------------------------------------------------- 인스타그램 (yt-dlp)
def fake_ig_probe(url):
    _record("ig.probe", url=url)
    d = os.environ.get("MOCK_REEL_DURATION", "45")
    return {"duration": None if d == "none" else float(d), "uploader": "mock_creator",
            "timestamp": 1765000000, "description": "목업 캡션: 프롬프트 공개! #AI", "title": "mock reel"}


def fake_ig_download(url, tmpdir):
    _record("ig.download", url=url)
    path = Path(tmpdir) / "reel.mp4"
    path.write_bytes(b"\x00" * 1024)
    dur = os.environ.get("MOCK_REEL_DOWNLOAD_DURATION")
    return {"path": str(path), "has_audio": True, "duration": float(dur) if dur else None}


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
    from backend.services import instagram
    instagram.probe = fake_ig_probe
    instagram.download = fake_ig_download
    transcript_core.YouTubeTranscriptApi = FakeTranscriptApi
    transcript_core._get_proxy_config = lambda: None
    _installed = True


def install_if_configured() -> bool:
    from backend.core.config import get_settings

    if get_settings().llm_mode == "mock":
        install()
        return True
    return False
