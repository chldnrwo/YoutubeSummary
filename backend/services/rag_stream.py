"""
RAG 답변 스트리밍 (ADR-015)

rag_agent.py(Frozen)는 수정하지 않습니다. 원본은 `genai.GenerativeModel(...)`을 모듈 속성으로 조회하므로,
rag_agent 모듈의 `genai` 참조만 위임 shim으로 바꿉니다. shim은 **현재 스레드에 스트림 수신자가 등록된 경우에만**
최종 답변 모델('gemini-2.5-flash')의 같은 프롬프트를 `stream=True`로 호출해 조각을 전달하고,
원본에는 이어붙인 전체 텍스트(.text)를 그대로 돌려줍니다. 그 외 호출·스레드는 원본과 완전히 동일하게 동작합니다.
→ 모델·프롬프트·검색·필터·재순위·로그 기록 모두 원본 그대로이며, 사용자는 첫 토큰부터 볼 수 있습니다.
"""
from __future__ import annotations

import queue
import threading
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Callable, Iterator

ANSWER_MODEL = 'gemini-2.5-flash'
_tls = threading.local()
_installed = False
_install_lock = threading.Lock()


class _StreamingModel:
    def __init__(self, real_model, sink: Callable[[str], None]):
        self._real = real_model
        self._sink = sink

    def generate_content(self, contents, **kwargs):
        resp = self._real.generate_content(contents, stream=True, **kwargs)
        parts: list[str] = []
        started = False
        for chunk in resp:
            text = chunk.text  # 차단 등으로 텍스트가 없으면 원본과 같이 예외 → rag_agent가 처리
            if not started:
                self._sink(None)  # 답변 생성 시작 신호
                started = True
            if text:
                parts.append(text)
                self._sink(text)
        return SimpleNamespace(text="".join(parts))

    def __getattr__(self, name):
        return getattr(self._real, name)


class _GenaiShim:
    def __init__(self, real):
        self._real = real

    def GenerativeModel(self, model_name, *args, **kwargs):  # noqa: N802 — 원본 API 이름 유지
        model = self._real.GenerativeModel(model_name, *args, **kwargs)
        sink = getattr(_tls, "sink", None)
        if sink is not None and model_name == ANSWER_MODEL:
            return _StreamingModel(model, sink)
        return model

    def __getattr__(self, name):
        return getattr(self._real, name)


def install() -> None:
    """rag_agent 모듈의 genai 참조를 shim으로 교체 (멱등)"""
    global _installed
    with _install_lock:
        if _installed:
            return
        import rag_agent

        rag_agent.genai = _GenaiShim(rag_agent.genai)
        _installed = True


PERIOD_DAYS = {"7d": 7, "14d": 14, "30d": 30}
CATEGORIES = ["경제", "IT", "문화", "그 외"]


def build_filters(category: str | None, period: str | None, now: datetime | None = None) -> dict:
    """레거시 RAG 화면 필터와 동일한 dict"""
    filters: dict = {}
    if category and category in CATEGORIES:
        filters['category'] = category
    if period in PERIOD_DAYS:
        filters['cutoff_date'] = ((now or datetime.utcnow()) - timedelta(days=PERIOD_DAYS[period])).strftime("%Y-%m-%d")
    return filters


def ask_stream(db: Path, chroma_path: Path, api_key: str, user_id: int, query: str, session_id: int | None,
               category: str | None = None, period: str | None = None) -> Iterator[dict]:
    """
    이벤트 생성기 (동기). 백그라운드 스레드에서 원본 RAGAgent.answer를 실행합니다.
      {"type":"stage","stage":"search"} → {"type":"stage","stage":"answer"} → {"type":"delta","text":...}*
      → {"type":"done", answer, citations, retrieval_log, session_id, processing_time_ms}
    저장은 레거시와 동일: 새 대화면 세션 생성(제목 = 질문 30자) 후 질문·답변 저장.
    """
    from backend.services import rag_store
    from rag_agent import RAGAgent

    install()
    history = rag_store.history(db, user_id, session_id, 50) if session_id else []
    events: queue.Queue = queue.Queue()
    result: dict = {}

    def sink(text):
        events.put({"type": "stage", "stage": "answer"} if text is None else {"type": "delta", "text": text})

    def run():
        _tls.sink = sink
        try:
            agent = RAGAgent(db_path=str(db), chroma_path=str(chroma_path), api_key=api_key, user_id=user_id)
            result["response"] = agent.answer(query, filters=build_filters(category, period), chat_history=history)
        except Exception as e:  # 레거시: 화면에 오류 표시, 저장하지 않음
            result["error"] = str(e)
        finally:
            _tls.sink = None
            events.put(None)

    t = threading.Thread(target=run, name="rag-answer", daemon=True)
    yield {"type": "stage", "stage": "search"}
    t.start()
    while True:
        ev = events.get()
        if ev is None:
            break
        yield ev
    t.join()

    if "error" in result:
        yield {"type": "error", "message": f"RAG 검색/답변 중 오류가 발생했습니다: {result['error']}"}
        return
    resp = result["response"]
    sid = session_id
    if sid is None:
        sid = rag_store.create_session(db, user_id, query[:30] + ("..." if len(query) > 30 else ""))
    rag_store.save_chat(db, user_id, query, resp.answer, sid)
    yield {"type": "done", "answer": resp.answer, "citations": [asdict(c) for c in resp.citations],
           "retrieval_log": resp.retrieval_log, "confidence": resp.confidence,
           "processing_time_ms": resp.processing_time_ms, "session_id": sid}
