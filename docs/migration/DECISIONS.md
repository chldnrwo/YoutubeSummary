# 설계 결정 기록 (ADR)

## ADR-001 목표 스택: FastAPI + SQLite 작업 큐 Worker + React(Vite) + TanStack Query
- **맥락**: Streamlit은 모든 상호작용마다 스크립트 전체를 리런하고, LLM 작업이 동기로 실행되어 체감 성능에 구조적 한계가 있습니다(BENCHMARK.md 1절: 위키 전환 10.5초, 일반 메뉴 전환 약 0.4초+).
- **결정**: 백엔드는 FastAPI, 비동기 작업은 SQLite 기반 영속 큐 + 별도 Worker 프로세스, 프론트엔드는 React + Vite + TS + TanStack Query로 합니다.
- **검토한 대안**: Streamlit 최적화만 하기(근본 해결 불가), Next.js(SSR이 필요 없음), HTMX(차트·대화형 UI가 복잡해짐).
- **결과**: 전환 기간에는 Streamlit(`app.py`)이 같은 DB를 쓰면서 계속 동작합니다(롤백 경로).

## ADR-002 Frozen 영역
- **맥락**: 분석 품질을 떨어뜨리지 않아야 합니다.
- **결정**: 아래 정의는 원본 소스를 바이트 단위로 보존하며 이동만 허용합니다. `backend/tools/check_frozen.py`가 원본(git `main` 기준 app.py 등)과 비교합니다.
  - app.py: `A_PLUS_SYSTEM_PROMPT_V2`, `QWEN_MODELS`, `_call_gemini`, `_call_qwen`, `_parse_analysis_response`, `_normalize_pipeline_mode`, `analyze_with_gemini`, `get_transcript`, `_get_proxy_config`, `_get_cached_transcript`, `extract_video_id`, `SYSTEM_INSTRUCTION_NEWSPAPER`, `generate_newspaper_section`, `DEFAULT_KEY_FIGURES_FACTSHEET`
  - 파일 전체 보존: `retrieval.py`, `rag_agent.py`, `insight_pipeline_d.py`, `search_quality_log.py`, `wiki.py`의 추출 로직(`call_gemini_extract`, `extract_wiki_data`, `match_entity`, `upsert_entity`, `_parse_extraction_response`)
- **예외 처리 방식**: 경로나 DB 접근 방식처럼 동작과 무관한 차이는 원본 함수 바깥(호출부·주입)에서 해결합니다.

## ADR-003 로컬 개발 Python 3.12
- **맥락**: `retrieval.py:65`의 f-string 중첩 따옴표는 Python 3.12 이상 문법입니다. 로컬 기본 Python은 3.11입니다.
- **결정**: uv로 만든 `.venv`(Python 3.12.16)를 씁니다. 시스템 Python은 변경하지 않습니다.
- **후속 작업**: 운영 서버의 Python 버전은 Step 7 런북에서 확인합니다.

## ADR-004 기준선 측정 방식
- 레거시 앱 자체 지연은 Streamlit AppTest로 측정합니다. 가짜 자격증명(만료일 2099)과 세션 상태 주입을 써서 외부 API 호출이 0건입니다. 브라우저로 측정하려면 OAuth 로그인이 필요해 제외했습니다.
- `app.py`는 import하면 UI가 실행되므로, 원본 함수는 AST로 추출해 실행합니다(`backend/tools/legacy_loader.py`).
