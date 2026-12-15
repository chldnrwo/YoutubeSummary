"""RAG 대화 세션·기록 저장소 (사용자 범위 제한, 레거시 동작 동일)"""
from __future__ import annotations

import json
from pathlib import Path

from backend.core.db import get_conn, transaction


def list_sessions(db: Path, user_id: int) -> list[dict]:
    rows = get_conn(db).execute(
        "SELECT id, title, created_at FROM rag_sessions WHERE user_id = ? ORDER BY id DESC", (user_id,))
    return [{"id": r[0], "title": r[1], "created_at": r[2]} for r in rows]


def owns_session(db: Path, user_id: int, session_id: int) -> bool:
    return get_conn(db).execute("SELECT 1 FROM rag_sessions WHERE id = ? AND user_id = ?",
                                (session_id, user_id)).fetchone() is not None


def create_session(db: Path, user_id: int, title: str) -> int:
    with transaction(db) as conn:
        return conn.execute("INSERT INTO rag_sessions (user_id, title) VALUES (?, ?)", (user_id, title)).lastrowid


def delete_session(db: Path, user_id: int, session_id: int) -> bool:
    with transaction(db) as conn:
        if not conn.execute("SELECT 1 FROM rag_sessions WHERE id = ? AND user_id = ?", (session_id, user_id)).fetchone():
            return False
        conn.execute("DELETE FROM rag_chat_history WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM rag_sessions WHERE id = ?", (session_id,))
        return True


def save_chat(db: Path, user_id: int, query: str, response: str, session_id: int | None = None,
              citations: list | None = None) -> None:
    cj = json.dumps(citations, ensure_ascii=False) if citations else None
    with transaction(db) as conn:
        if session_id:
            conn.execute("INSERT INTO rag_chat_history (user_id, query, response, session_id, citations_json) VALUES (?, ?, ?, ?, ?)",
                         (user_id, query, response, session_id, cj))
        else:
            conn.execute("INSERT INTO rag_chat_history (user_id, query, response, citations_json) VALUES (?, ?, ?, ?)",
                         (user_id, query, response, cj))


def history(db: Path, user_id: int, session_id: int | None = None, limit: int = 50) -> list[dict]:
    """최근 limit개를 과거→최근 순으로 (레거시 get_rag_history 동일)"""
    if session_id:
        rows = get_conn(db).execute(
            "SELECT query, response, created_at, citations_json FROM rag_chat_history WHERE user_id = ? AND session_id = ? ORDER BY id DESC LIMIT ?",
            (user_id, session_id, limit)).fetchall()
    else:
        rows = get_conn(db).execute(
            "SELECT query, response, created_at, citations_json FROM rag_chat_history WHERE user_id = ? AND session_id IS NULL ORDER BY id DESC LIMIT ?",
            (user_id, limit)).fetchall()
    return [{"query": r[0], "response": r[1], "created_at": r[2],
             "citations": json.loads(r[3]) if r[3] else []} for r in reversed(rows)]


def clear_history(db: Path, user_id: int, session_id: int | None = None) -> None:
    with transaction(db) as conn:
        if session_id:
            conn.execute("DELETE FROM rag_chat_history WHERE user_id = ? AND session_id = ?", (user_id, session_id))
        else:
            conn.execute("DELETE FROM rag_chat_history WHERE user_id = ?", (user_id,))
