"""AI 신문 발행 (레거시 '내 신문' 화면 로직 이식, 생성 함수는 Frozen generate_newspaper_section 사용)"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Callable

from backend.core.db import get_conn, rows_to_dicts, transaction
from backend.services.insights import insights_for_newspaper

NEWSPAPER_CATEGORIES = ['경제', 'IT', '문화', '그 외']


def list_newspapers(db: Path, user_id: int) -> list[dict]:
    return rows_to_dicts(get_conn(db).execute(
        "SELECT * FROM newspapers WHERE user_id = ? ORDER BY created_at DESC", (user_id,)))


def save_newspaper(db: Path, user_id: int, title: str, target_period: str, content: str) -> int:
    with transaction(db) as conn:
        return conn.execute("INSERT INTO newspapers (user_id, title, target_period, content) VALUES (?, ?, ?, ?)",
                            (user_id, title, target_period, content)).lastrowid


def build_newspaper(db: Path, user_id: int, start: date, end: date, api_key: str,
                    generate_section: Callable[[str, str, str], str] | None = None,
                    on_progress: Callable[[str], None] | None = None) -> dict | None:
    """
    레거시와 동일: 기간 내 분석을 카테고리(경제/IT/문화/그 외)로 나눠 섹션별로 순차 생성 후 저장.
    대상이 없으면 None.
    """
    if generate_section is None:
        from backend.services.analysis_core import generate_newspaper_section as generate_section

    targets = insights_for_newspaper(db, user_id, start.isoformat(), end.isoformat())
    if not targets:
        return None
    categories: dict[str, list] = {c: [] for c in NEWSPAPER_CATEGORIES}
    for ins in targets:
        cat = ins['category'] if ins['category'] and ins['category'] in categories else '그 외'
        categories[cat].append(ins)

    final_newspaper = f"# 🗞️ Insight Magazine ({start.strftime('%Y-%m-%d')} ~ {end.strftime('%Y-%m-%d')})\n\n"
    for cat_name, ins_list in categories.items():
        if ins_list:
            compiled_text = ""
            for i, ins in enumerate(ins_list):
                compiled_text += f"## [자료 {i+1}] {ins['title']}\n"
                compiled_text += f"{ins['analysis_result']}\n\n"
            if on_progress:
                on_progress(cat_name)
            section_article = generate_section(cat_name, compiled_text, api_key)
            final_newspaper += f"---\n# 🏛️ [{cat_name} 섹션]\n\n{section_article}\n\n"

    title = f"Insight Magazine ({start.strftime('%Y.%m.%d')} - {end.strftime('%Y.%m.%d')})"
    target_period = f"{start.strftime('%Y-%m-%d')} ~ {end.strftime('%Y-%m-%d')}"
    newspaper_id = save_newspaper(db, user_id, title, target_period, final_newspaper)
    return {"id": newspaper_id, "title": title, "target_period": target_period, "source_count": len(targets)}
