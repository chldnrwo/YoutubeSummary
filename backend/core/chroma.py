"""
ChromaDB 접근 단일화 (ADR-011)

운영(다중 프로세스: API + Worker):
    CHROMA_HOST/CHROMA_PORT 지정 → 단일 `chroma run` 서버가 데이터 디렉터리를 소유하고,
    모든 프로세스는 HttpClient로 접근합니다. 디렉터리를 여러 프로세스가 직접 열지 않습니다.

개발·테스트(단일 프로세스):
    CHROMA_HOST 미지정 → 프로세스당 PersistentClient 1개를 공유하고, 프로세스 간 파일 락으로 쓰기를 직렬화합니다.

Frozen 코드(retrieval.search_vector)는 내부에서 `chromadb.PersistentClient(path=...)`를 호출하므로,
install_client_redirect()로 해당 진입점을 공유 클라이언트로 돌립니다 (경로가 설정과 같을 때만).
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from pathlib import Path

import chromadb
from filelock import FileLock

from backend.core.config import Settings, get_settings

COLLECTION = "insights_collection"

_lock = threading.Lock()
_client = None
_settings: Settings | None = None
_OriginalPersistentClient = chromadb.PersistentClient


def configure(settings: Settings) -> None:
    """프로세스(또는 테스트)에서 사용할 설정 지정 — 클라이언트 재생성"""
    global _settings, _client
    with _lock:
        _settings = settings
        _client = None


def _current() -> Settings:
    return _settings or get_settings()


def _make_client(settings: Settings):
    if settings.chroma_host:
        return chromadb.HttpClient(host=settings.chroma_host, port=settings.chroma_port)
    return _OriginalPersistentClient(path=str(settings.chroma_path))


def get_client(settings: Settings | None = None):
    global _client
    with _lock:
        if _client is None:
            _client = _make_client(settings or _current())
        return _client


def reset_client() -> None:
    """테스트용: 설정 변경 후 클라이언트 재생성"""
    global _client
    with _lock:
        _client = None


def install_client_redirect(settings: Settings | None = None) -> None:
    """chromadb.PersistentClient(path=설정경로) 호출을 공유 클라이언트로 대체 (멱등)"""
    settings = settings or _current()
    configured = Path(settings.chroma_path).resolve()

    def redirected(path: str = "./chroma", *args, **kwargs):
        if Path(path).resolve() == configured:
            return get_client(settings)
        return _OriginalPersistentClient(path=path, *args, **kwargs)

    chromadb.PersistentClient = redirected


@contextmanager
def write_lock(settings: Settings | None = None):
    """로컬 모드에서 프로세스 간 쓰기 직렬화 (서버 모드에서는 서버가 직렬화하므로 no-op)"""
    settings = settings or _current()
    if settings.chroma_host:
        yield
        return
    lock_path = Path(settings.chroma_path).parent / (Path(settings.chroma_path).name + ".write.lock")
    with FileLock(str(lock_path), timeout=60):
        yield


def collection():
    return get_client().get_or_create_collection(name=COLLECTION)


def doc_id(insight_id: int, video_id: str) -> str:
    """레거시 규칙 동일: insight_{DBID}_{VIDEOID}"""
    return f"insight_{insight_id}_{video_id}"


def upsert_insight_doc(insight_id: int, video_id: str, embedding: list[float], document: str, metadata: dict) -> None:
    with write_lock():
        collection().upsert(ids=[doc_id(insight_id, video_id)], embeddings=[embedding],
                            metadatas=[metadata], documents=[document])


def delete_insight_doc(insight_id: int, video_id: str) -> None:
    with write_lock():
        collection().delete(ids=[doc_id(insight_id, video_id)])


def has_insight_doc(insight_id: int, video_id: str) -> bool:
    return bool(collection().get(ids=[doc_id(insight_id, video_id)])["ids"])
