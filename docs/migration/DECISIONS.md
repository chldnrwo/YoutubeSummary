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

## ADR-005 SQLite PRAGMA: WAL 사용, foreign_keys는 OFF 유지
- WAL은 마이그레이션 시 DB 파일에 영구 설정합니다. 레거시 앱과 호환되며, 읽기와 쓰기가 서로를 막지 않습니다.
- `foreign_keys`는 레거시가 OFF로 운영해 왔습니다. ON으로 바꾸면 기존 고아 레코드와 CASCADE 동작 차이 때문에 결과가 달라질 수 있어 OFF를 유지합니다. 참조 무결성은 서비스 계층에서 처리합니다.
- 연결마다 `busy_timeout=5000`, `synchronous=NORMAL`을 적용합니다(`backend/core/db.py`).

## ADR-006 위키 조회 쿼리에 보조 정렬 키 추가
- **맥락**: `ORDER BY mention_count DESC` 등 1차 키만 있는 정렬은 동점 순서가 실행 계획에 따라 달라집니다. 인덱스를 추가하자 동점 순서와 LIMIT 경계 항목이 바뀌었습니다. 레거시 자체도 쿼리마다 순서가 일관되지 않았습니다(id 오름차순인 경우와 내림차순인 경우 혼재).
- **결정**: `wiki.py`의 조회 함수 7곳에 보조 키(id 또는 channel_title)를 명시해 결과를 결정적으로 만듭니다. 관측된 레거시 순서를 최대한 따랐습니다. 엔터티 주장은 id DESC, 전체 주장은 id ASC입니다. 위키 추출 로직(Frozen)은 손대지 않았습니다.
- **검증**: `test_wiki_queries_deterministic_and_fast`는 인덱스 유무와 관계없이 결과가 완전히 같은지 확인합니다. `test_wiki_queries_semantically_equal_to_legacy`는 main 브랜치 원본과 비교해 1차 키 순서와 동점 그룹의 행 집합이 같은지 확인합니다.

## ADR-007 인덱스 전략: 좁은 커버링 인덱스
- **맥락**: insights 행은 자막(평균 수만 자) 때문에 overflow 페이지를 가집니다. `transcript` 뒤에 있는 컬럼(created_at, user_id, published_at 등)을 읽을 때마다 overflow 체인을 따라가야 해서 비용이 큽니다.
- **결정**: 목록용 커버링 인덱스(`idx_insights_meta`)와 조인용 좁은 인덱스(`idx_insights_id_pub (id, published_at)`)를 만들고, `ANALYZE` 통계를 생성합니다. 넓은 커버링 인덱스는 SQLite 플래너가 rowid 조회보다 선호하지 않아 효과가 없었습니다.
- **결과**: 쿼리 코드를 바꾸지 않고 레거시 위키 전환이 10.5초에서 0.6초로 줄었습니다.

## ADR-008 레거시 app.py는 수정하지 않음, 원본 로직은 생성기로 복제
- **맥락**: 계획 초안에는 "app.py가 services를 import"가 있었습니다. 그런데 운영 systemd에 `APP_ENV`가 없어 services의 설정 기본값(테스트 경로)이 적용되면, 자막 캐시 DB 경로 등이 바뀌어 레거시 동작이 달라질 위험이 있었습니다.
- **결정**: `app.py`는 롤백 경로로 원본 그대로 둡니다(Frozen 정의는 check_frozen 4번 항목으로 감시). 비UI 원본 정의는 `backend/tools/gen_verbatim.py`가 `git show main:app.py`에서 추출해 `backend/services/*_core.py`로 **바이트 동일하게** 생성합니다. 원본이 참조하는 전역(DB_PATH, CONFIG_PATH)은 생성 파일 헤더에서 설정값으로 바인딩합니다.
- **결과**: 전환 기간에는 코드가 중복되지만, Step 7 전환 후 app.py를 제거하면 해소됩니다. 동일성은 `python -m backend.tools.check_frozen`(48개 항목)과 pytest가 보장합니다.

## ADR-009 레거시 데이터 정합성 결함 수정 (분석·검색 로직은 무변경)
신규 서비스에서 다음 결함을 수정했습니다. 레거시 app.py는 그대로입니다.
1. **신규 사용자 로그인 실패**: 레거시 `upsert_user`는 모든 신규 사용자에게 user_id NULL 데이터를 귀속시킵니다. 스케줄러가 만든 중복 NULL 종목(운영 사본 11건)과 UNIQUE 충돌이 나서 IntegrityError가 발생하고, 결과적으로 로그인이 불가능했습니다. → 최초 사용자일 때만 귀속하고, 종목은 `UPDATE OR IGNORE`로 처리합니다.
2. **주식 자동 수집 오저장**: 레거시 `scheduled_fetch_all`은 `get_or_create_stock(symbol, name)`을 user_id 없이 호출해, NULL 사용자 종목을 새로 만들고 거기에 저장했습니다. 그래서 사용자 종목에는 자동 수집이 반영되지 않았습니다. → 각 종목 id에 직접 저장합니다(`stocks.scheduled_targets`).
3. **삭제 시 검색 색인 잔존**: 레거시 삭제는 insights·read_insights만 지워 FTS와 Chroma에 항목이 남았고, RAG가 삭제된 문서를 찾을 수 있었습니다. → FTS 'delete' 명령을 같은 트랜잭션에서 실행하고, Chroma 문서는 작업 큐로 삭제합니다.
4. **재분석 시 검색 색인 미갱신**: 레거시 재분석은 insights 행만 갱신했습니다. → 재분석 작업에서 FTS와 Chroma를 갱신합니다(Step 3). 위키 재추출은 레거시와 같이 하지 않습니다.

## ADR-010 외부 API mock (LLM_MODE=mock)
- `backend/core/llm_mock.install()`은 SDK 진입점(`google.genai.Client`, `google.generativeai.GenerativeModel/embed_content/configure`, 자막 API)만 교체합니다. Frozen 함수 본문은 그대로 실행됩니다.
- 분석 경로 동일성 테스트: 신규 서비스와 레거시 원본이 mock SDK에 보내는 요청(모델, 시스템 프롬프트, 본문)과 반환값이 완전히 같은지 비교합니다.
- `MOCK_LLM_LATENCY_MS`로 외부 지연을 모사합니다. 앱 자체 지연을 측정할 때는 0으로 둡니다.
