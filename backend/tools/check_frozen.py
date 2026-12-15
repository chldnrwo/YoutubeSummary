"""
Frozen 영역 동일성 검사 (ADR-002)

검사 항목:
1. backend/services/*_core.py 생성 구간의 각 정의 == main 브랜치 app.py의 동일 정의 (바이트 동일, 줄바꿈 정규화)
2. 파일 전체 보존 대상(retrieval.py, rag_agent.py, insight_pipeline_d.py, search_quality_log.py) == main
3. wiki.py의 추출 로직 정의 == main
4. 작업 브랜치 app.py의 Frozen 정의 == main (레거시 앱이 롤백 경로로 원본을 유지하는지)

실행: python -m backend.tools.check_frozen   (불일치 시 종료 코드 1)
"""
from __future__ import annotations

import sys
from pathlib import Path

from backend.tools.gen_verbatim import GENERATED_MARK, MODULES, REPO_ROOT, SERVICES, extract, main_source

WHOLE_FILES = ["retrieval.py", "rag_agent.py", "insight_pipeline_d.py", "search_quality_log.py"]
WIKI_FROZEN = [
    "CURRENT_EXTRACTION_VERSION", "ENTITY_TYPES", "CLAIM_TYPES", "SENTIMENTS", "RELEVANCE_LEVELS",
    "RELATION_TYPES", "SYSTEM_INSTRUCTION_WIKI_EXTRACT", "match_entity", "upsert_entity",
    "_parse_extraction_response", "call_gemini_extract", "extract_wiki_data", "merge_entities",
]
APP_FROZEN = [n for spec in MODULES.values() for n in spec["names"]]


def _norm(s: str) -> str:
    return s.replace("\r\n", "\n")


def check() -> list[str]:
    problems: list[str] = []
    app_main = main_source("app.py")

    # 1. 생성 모듈
    for fname, spec in MODULES.items():
        text = _norm((SERVICES / fname).read_text(encoding="utf-8"))
        if GENERATED_MARK not in text:
            problems.append(f"{fname}: 생성 마크 없음")
            continue
        try:
            got = extract(text, spec["names"])
        except KeyError as e:
            problems.append(f"{fname}: {e}")
            continue
        want = extract(app_main, spec["names"])
        for n in spec["names"]:
            if _norm(got[n]) != _norm(want[n]):
                problems.append(f"{fname}:{n} 원본과 다름")

    # 2. 파일 전체 보존
    for f in WHOLE_FILES:
        if _norm((REPO_ROOT / f).read_text(encoding="utf-8")) != _norm(main_source(f)):
            problems.append(f"{f}: main과 다름")

    # 3. wiki 추출 로직
    wiki_now = _norm((REPO_ROOT / "wiki.py").read_text(encoding="utf-8"))
    wiki_main = _norm(main_source("wiki.py"))
    a, b = extract(wiki_now, WIKI_FROZEN), extract(wiki_main, WIKI_FROZEN)
    problems += [f"wiki.py:{n} 원본과 다름" for n in WIKI_FROZEN if a[n] != b[n]]

    # 4. 레거시 app.py 보존
    app_now = _norm((REPO_ROOT / "app.py").read_text(encoding="utf-8"))
    a, b = extract(app_now, APP_FROZEN), extract(app_main, APP_FROZEN)
    problems += [f"app.py:{n} 원본과 다름" for n in APP_FROZEN if a[n] != b[n]]
    return problems


if __name__ == "__main__":
    probs = check()
    if probs:
        print("[FROZEN] 불일치:")
        for p in probs:
            print("  -", p)
        sys.exit(1)
    total = len(APP_FROZEN) + len(WHOLE_FILES) + len(WIKI_FROZEN)
    print(f"[FROZEN] OK — {total}개 항목이 main 원본과 동일")
