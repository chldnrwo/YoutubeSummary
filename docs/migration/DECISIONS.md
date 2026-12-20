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

## ADR-011 Chroma 동시성: 운영은 서버 모드 단일 소유자, 개발은 단일 프로세스 공유 클라이언트
- **맥락**: API와 Worker 두 프로세스가 같은 `chroma_db/`를 각각 PersistentClient로 열면, 프로세스별 메모리 HNSW 캐시와 SQLite 메타데이터가 어긋나 쓰기가 유실되거나 손상될 수 있습니다.
- **결정**: `CHROMA_HOST`를 지정하면 `chroma run --path <dir>`(127.0.0.1 바인딩) 하나가 디렉터리를 소유하고, 모든 프로세스는 HttpClient로 접근합니다. 기존 디렉터리 형식을 그대로 읽습니다(운영 사본 3,758건 로드, 동일 쿼리의 top-20 id가 PersistentClient 결과와 일치, 34ms). 접근은 `backend/core/chroma.py` 한 곳으로 모읍니다. Frozen인 `retrieval.search_vector`가 내부에서 만드는 PersistentClient는 `install_client_redirect()`가 경로 일치 시 공유 클라이언트로 돌려줍니다(본문 무변경).
- **로컬 모드**(`CHROMA_HOST` 없음): 프로세스당 클라이언트 1개와 파일 락으로 쓰기를 직렬화합니다. **단일 프로세스(개발·테스트) 전용**이며, 다중 프로세스 운영에서는 서버 모드가 필수입니다(Step 7 systemd에 chroma 유닛 추가).
- 쓰기는 모두 upsert(결정적 id `insight_{id}_{video_id}`)입니다. 레거시 `add`는 재시도 시 중복 예외가 납니다.
- **검증**: 실제 `chroma run` 서버에 두 프로세스가 동시에 40건씩, 재시도 모사를 포함해 2회 upsert → 80건, 최신 문서 반영(test_chroma_server_mode_concurrent_writers_from_two_processes).

## ADR-012 영속 작업 큐: 정확히 1회 저장과 LLM 재호출 방지
- **jobs 테이블**(마이그레이션 v4, `backend/services/jobs.py`): `dedupe_key` 부분 UNIQUE(queued/running) → 같은 영상을 다시 제출하면 기존 job을 반환합니다. `once=True`(스케줄)는 완료된 키도 재사용하지 않습니다.
- **claim**: `UPDATE … WHERE id=(SELECT … LIMIT 1) RETURNING` 단일 문장으로 원자적으로 가져옵니다(6스레드가 30건을 경쟁해도 중복 0). 리스가 만료된 running만 재획득할 수 있습니다.
- **펜싱**: 체크포인트, complete, fail은 모두 `locked_by=나 AND status='running'` 조건입니다. 리스를 잃은 워커의 늦은 쓰기는 무시하고 `LeaseLost`로 중단합니다.
- **단계 체크포인트**(steps_json): transcript → llm → saved → chroma → wiki. `saved` 단계는 insights INSERT, FTS INSERT, 체크포인트 기록을 **한 트랜잭션**으로 처리해, 크래시가 어느 시점에 나도 중복 저장이 생기지 않습니다. 재시도 시 완료된 단계는 건너뛰므로 Gemini와 자막을 다시 호출하지 않습니다(테스트로 검증: 저장 직전 크래시 → attempts=2, generate_content 1회, 자막 1회, 행 1개).
- **재시도 분류**: 429/5xx/timeout/connection/rate limit/DB 잠금만 재시도하며, 지수 백오프(5s·10s…)를 적용합니다. ValueError, 자막 없음, 권한 오류는 즉시 error로 처리합니다.
- **Chroma 실패**: 레거시와 같이 분석은 성공으로 처리하고, `index_insight` 작업(dedupe)으로 따로 재시도합니다. 위키 실패는 레거시와 같이 wiki_extracted=-1로 남깁니다.
- **동시성**: 기본 3 슬롯(레거시 ThreadPoolExecutor와 동일)이며, 하트비트 주기는 리스의 1/3입니다. 주식 자동 수집은 Worker 스케줄러가 평일 18:00에 `stocks:<날짜>` 키로 하루 1회만 등록합니다. API를 여러 개 띄워도 중복 수집이 없습니다.

## ADR-013 FTS 외부 콘텐츠 색인 재구축 (마이그레이션 v5)
- **맥락**: 레거시는 재분석과 삭제 때 FTS를 갱신하지 않아 색인이 콘텐츠와 어긋나 있습니다. 운영 사본에서 `integrity-check rank=1`이 실패하고, 색인 3,722건 대비 행 3,736건입니다. 이 상태에서 행 단위 'delete'를 실행하면 색인이 더 손상될 수 있습니다.
- **결정**: 마이그레이션 v5에서 insights_fts, claims_fts, entities_fts를 'rebuild'합니다(운영 사본 기준 약 10초, 1회). 콘텐츠 테이블은 건드리지 않습니다. 이후 신규 서비스는 삭제·재분석 시 FTS를 같은 트랜잭션에서 갱신합니다.
- **결과/리스크**: 전환 기간에 레거시 UI로 재분석하거나 삭제하면 다시 어긋납니다. 운영 전환 런북(Step 7)에서 전환 직전 마이그레이션을 실행하고, 병행 운영 중에는 레거시의 재분석·삭제 사용을 피하도록 안내합니다.

## ADR-014 인증·CSRF: 레거시 세션 호환 + double-submit 토큰
- **세션**: `sessions` 테이블과 `login_session_id` 쿠키를 그대로 씁니다. 레거시에서 로그인한 세션도 새 API에서 유효하며, 최초 1회만 YouTube로 사용자를 확인해 `sessions.user_id`에 매핑합니다(v6, ADD COLUMN). 서버 측 만료는 created_at + 30일로, 쿠키 만료와 같습니다. 새 쿠키는 httpOnly라 레거시 Streamlit(JS 쿠키 매니저)은 읽지 못합니다. 병행 운영 중 레거시를 쓰면 다시 로그인해야 합니다.
- **OAuth**: redirect_uri는 레거시와 같은 사이트 루트입니다. Google Console의 기존 등록값을 그대로 쓰므로 사용자 작업이 필요 없습니다. 프론트 루트 라우트가 `code/state`를 받아 `POST /api/auth/callback`으로 전달합니다. 추가 방어로, state를 `oauth_state` 쿠키와 대조해 로그인 CSRF를 막습니다. state는 단일 UPDATE…RETURNING으로 소유권을 얻으며 1회용입니다. 레거시의 PROCESSING 스핀락은 이것으로 대체합니다.
- **CSRF**: SameSite=Lax 세션 쿠키 + double-submit 토큰(`csrf_token` 쿠키 ↔ `X-CSRF-Token`) + Origin/Referer 허용 목록을 모든 변경 메서드에 적용합니다.
- **권한**: user_id는 세션에서만 얻습니다. 다른 사용자의 리소스는 404입니다. 사용자별 교차 접근 테스트는 insight, job, rag 세션, 종목, 그룹, 엔터티, 병합, 목록 엔드포인트를 다룹니다.
- **키**: Gemini/Qwen 키는 서버 설정(config.json/env)에서만 읽습니다. 레거시의 세션별 키 입력 UI는 제거했습니다.
- **개발 로그인**: `DEV_LOGIN=1`이고 production이 아닐 때만 동작합니다(E2E용). production에서는 설정 단계에서 강제로 False가 됩니다.

## ADR-015 RAG 스트리밍 shim, 위키 사용자 범위
- rag_agent.py(Frozen)의 `genai` 모듈 참조만 위임 shim으로 바꿉니다. 스트림 수신자가 등록된 스레드에서만 최종 답변 모델(gemini-2.5-flash)을 같은 프롬프트로 `stream=True` 호출하고, 원본에는 이어붙인 `.text`를 돌려줍니다. 테스트로 검증한 내용: 원본 실행 결과와 답변·인용이 같고, 프롬프트가 같으며, 수신자가 없는 스레드는 비스트리밍으로 원본 그대로 동작합니다.
- 위키 조회는 wiki.py 원본 함수를 그대로 쓰되, entity_id만 받는 상세·주장·병합은 먼저 소유권을 확인합니다. 레거시가 사용자 범위 없이 집계하던 채널 요약의 논조·최근 주장과 주장 탭 채널 목록은 사용자 범위로 제한합니다. 단일 사용자 데이터에서는 고아 주장(삭제된 분석의 주장)이 빠지는 것 외에 결과가 같습니다. 채널 요약의 N+1 조회는 윈도 함수 4쿼리로 바꿨습니다(주제 top5 정렬 규칙은 원본과 같고, 테스트로 일치를 확인).

## ADR-016 구독 피드: DB 캐시 + 백그라운드 갱신
- 레거시는 세션 메모리에 캐시하고 새로고침마다 순차 조회(채널 수 × API 호출)를 해서 수십 초가 걸렸습니다. 신규는 `feed_cache`(v6) 테이블에 저장하고 화면은 즉시 표시합니다. 캐시가 30분을 넘었거나 없으면 `refresh_feed` 작업을 dedupe 키로 하나만 등록하며, 작업은 8개 병렬로 조회합니다.
- 피드에서 분석을 요청하면 채널·게시일은 서버 캐시 값을 씁니다(클라이언트 값을 믿지 않음). 카드 상태는 기존 분석 여부와 활성 작업 상태로 계산하므로, 레거시처럼 재시작해도 사라지지 않습니다.
- 알려진 제약: 레거시 스키마의 `hidden_videos.video_id`가 사용자와 무관하게 UNIQUE라, 다른 사용자가 이미 숨긴 영상은 숨김 처리가 무시됩니다. 테이블을 재구성해야 하므로 현재 단일 사용자 운영에서는 보류합니다.

## ADR-017 프론트엔드 구조: 라우트 = 메뉴, 서버 상태는 TanStack Query
- 메뉴 8개를 URL 라우트로 바꿨습니다(`/`, `/feed`, `/wiki`, `/wiki/entity/:id`, `/stocks`, `/consensus`, `/newspapers`, `/summary`, `/rag/:sessionId`, `/insights/:id`). 뒤로가기와 새로고침, 링크 공유가 가능합니다.
- 서버 데이터는 TanStack Query 캐시만 원천으로 씁니다(staleTime 30초). 메뉴를 다시 열면 캐시에서 즉시 그리고, 읽음·삭제는 낙관적으로 갱신합니다. 작업 완료는 SSE `/api/jobs/stream`으로 받아 유형별로 관련 쿼리를 무효화하며(SSE가 끊기면 3초 폴링), 결과는 토스트로 알립니다.
- 첫 화면(URL 분석)을 제외한 화면은 지연 로드합니다. 메뉴에 hover하거나 유휴 시간 1.5초가 지나면 미리 받아 둬서 전환 지연이 체감되지 않습니다. 마크다운 렌더러도 본문을 처음 표시할 때 로드합니다.
- 차트 라이브러리는 도입하지 않았습니다. 레거시에는 차트가 없었고(표만 있음) 종가 추이 하나만 의존성 없는 SVG로 추가했습니다.
- 레거시 표기를 그대로 유지했습니다: 컨센서스 금액 `fmt_val`, YoY `calc_yoy`, 정렬 규칙(종목명은 코드포인트 순), CSV 헤더와 파일명, ChatGPT 프롬프트 문구. 레거시 CSV의 문자 그대로 출력된 `\n` 결함은 실제 줄바꿈으로 고쳤습니다. 포맷이 레거시 Python 출력과 같은지 vitest로 확인합니다.
- 화면 단위 ErrorBoundary를 둬서, 한 화면의 렌더 오류가 앱 전체를 비우지 않게 했습니다.

## ADR-018 Step 5 스모크에서 발견해 고친 백엔드 결함
- **동시 기동 마이그레이션**: API와 Worker가 동시에 뜨면, 한쪽이 v5 FTS 재구축(수십 초)을 하는 동안 다른 쪽이 busy_timeout 5초를 넘겨 "database is locked"로 종료됐습니다. 마이그레이션 연결만 대기 한도를 10분(`MIGRATE_LOCK_TIMEOUT_MS`)으로 늘리고, 쓰기 락을 얻은 뒤 적용 여부를 다시 확인해 중복 적용을 막았습니다(테스트: 두 스레드가 경쟁해도 1회만 적용).
- **피드 갱신 무한 재등록**: 캐시가 없을 때 갱신이 실패(로그인 만료·할당량 소진)하면, 프론트 폴링(2.5초)마다 GET이 새 작업을 등록해 실패가 반복됐습니다. 직전 갱신이 30분 안에 실패했다면 자동 등록하지 않고 `refresh_error`를 돌려줍니다. 🔄 새로고침(POST)은 계속 허용합니다. 할당량 오류를 반복 호출하지 않는 점은 "API 중복 호출 방지" 요건에도 부합합니다.


## ADR-019 독립 코드 리뷰 보완 (Critical 0 / High 5 / Medium 6 / Low 8)
리뷰 지적을 항목별로 처리한 결정입니다. Frozen 영역은 변경하지 않았고(check_frozen 통과), 스키마 변경은 ADD-only입니다(v8만 테이블 재구성, 아래).

**배포·의존성 (H1·H2·M1·M2·M3)**
- **H1** `requirements.txt` = 운영 의존성(신규 스택 + 분석 SDK + 롤백용 Streamlit)을 Python 3.12에서 검증한 버전으로 `==` 고정. `requirements-dev.txt`는 `-r requirements.txt` + pytest/httpx. fastapi·uvicorn·filelock이 dev에만 있던 문제 해소. 전이 의존성은 pip이 해석하므로 완전한 lock이 아님 → 필요하면 `uv pip compile`로 lock을 추가(별도 작업).
- **H2** `.github/workflows/deploy.yml`은 **`workflow_dispatch` 전용**으로 바꿨습니다: 수동 실행 + `confirm=DEPLOY` 입력 + `production` 환경(사용자가 GitHub에서 Required reviewers를 지정해야 승인 게이트가 작동). main 병합·push는 배포하지 않습니다. 검증은 `ci.yml`(테스트·Frozen 검사·프론트 빌드)이 담당. `target=new`는 레거시가 실행 중이면 중단.
- **M1** CSP `img-src`를 실제 사용 출처로 한정: 피드/상세 썸네일 `i.ytimg.com`·`img.youtube.com`, 프로필 `yt3.ggpht.com`·`yt3.googleusercontent.com`. 와일드카드 제거.
- **M2** Worker는 SIGTERM에서 새 작업을 받지 않고 `WORKER_SHUTDOWN_GRACE_S`(기본 120초)까지 기다린 뒤, 남은 작업을 대기열로 **반환**(`jobs.release`, 중단된 시도는 attempts에서 제외)하고 종료합니다. 반환 후에는 체크포인트부터 다른 Worker가 재개하며, 끝나지 못한 스레드의 늦은 쓰기는 펜싱으로 무시됩니다. `TimeoutStopSec=150 > 120`(테스트가 확인). API는 `--timeout-graceful-shutdown 10`, 세 서비스 모두 `Restart=always`(+기동 한도).
- **M3** 레거시(PersistentClient가 chroma_db를 직접 열고, 재분석·삭제 때 FTS 미갱신)와 신규(Chroma 서버)는 **동시에 실행하지 않습니다**: 신규 3개 유닛에 `Conflicts=insight-pipeline.service`(어느 쪽을 시작해도 다른 쪽이 멈춤). 전환·롤백 때 `python -m backend.tools.check_consistency`로 FTS·Chroma를 점검하고 `--fix-fts`/`--fix-chroma-extra`/`--enqueue-missing`으로 복구합니다(RUNBOOK 4·6절).

**쿠키·접근 제어 (H3·L8)**
- **H3** 신규 로그인은 별도 쿠키 `ip_session`(httpOnly)을 씁니다. 같은 이름 `login_session_id`를 httpOnly로 심으면 레거시 JS 쿠키 매니저가 읽기·덮어쓰기·삭제를 못 해 롤백 후 로그인 루프가 생깁니다. 신규 API는 `ip_session`을 우선, 없으면 레거시 `login_session_id`를 폴백으로 읽습니다(레거시에서 로그인한 브라우저도 그대로 로그인). 신규 스택은 레거시 쿠키를 절대 쓰지 않으며, 로그아웃만 두 세션을 모두 종료하고 두 쿠키를 지웁니다.
- **L8** 로그인 허용 목록 `ALLOWED_CHANNEL_IDS`(선택, env 또는 config.json `allowed_channel_ids`)와 관리자 `ADMIN_CHANNEL_IDS`. **허용 목록이 비어 있으면 모두 허용**합니다(사용자 결정: Google OAuth 동의 화면의 테스트 사용자 제한에 위임. 단 동의 화면을 '프로덕션'으로 게시하면 누구나 로그인하므로 그때는 목록을 채워야 함). 목록을 지정하면 OAuth 완료 시 사용자 행을 만들기 전과 모든 요청(기존 세션 포함)에서 검사합니다. 관리자는 **운영에서 비어 있으면 아무도 없음**(팩트시트 수정 불가, `/api/health`의 `access_configured=false`). 실제 관리자 값은 임의로 정하지 않았고 전환 전에 사용자가 설정합니다. 팩트시트 `PUT`은 관리자만(UI는 비관리자에게 읽기 전용).

**작업 큐·Worker (H4·H5·M4·L4~L7)**
- **H4** 하트비트 스레드가 DB 오류(잠금 등)로 죽지 않고 5초 간격으로 재시도(리스 120초 안에 복구). `JobContext`는 리스 상실을 감지하면 다음 체크포인트·진행 기록에서 `LeaseLost`로 중단. chroma·wiki 단계의 `except Exception`이 `LeaseLost`를 삼키던 문제 수정(재등록·오류 기록 없이 상위로 전파).
- **H5** 주식 작업(`fetch_stock`, `scheduled_stock_fetch`)은 전용 슬롯 1개에서만 실행하고, 일반 슬롯(3개)은 이 유형을 가져가지 않습니다. 전역 네이버 락을 기다려도 영상 분석 슬롯은 막히지 않습니다.
- **M4** 재시도 분류를 보수적으로 재작성: ① 영구 오류(400·401·403·404, 안전 차단·`PROHIBITED`, 잘못된 API 키, **일일 할당량 소진**, 자막 비활성)는 재시도하지 않음 ② HTTP 상태는 예외의 `code/status_code`로 판단(메시지 속 "500자" 같은 숫자에 반응하지 않음; 408·425·429·500·502·503·504만 재시도) ③ 속성이 없을 때만 좁은 문구(타임아웃·연결 끊김·과부하·DB 잠금). `blocked`·`ban`·`busy`·`connection` 단독 매칭 제거. LLM 호출 이후 단계는 체크포인트로 재호출하지 않습니다(ADR-012).
- **L4** 삭제와 재분석·색인이 경쟁해도 삭제된 분석의 FTS·Chroma 문서가 되살아나지 않습니다. 재분석 저장 트랜잭션은 행 존재를 확인하고(삭제됐으면 FTS 행을 만들지 않고 `skipped: deleted`로 종료), Chroma는 임베딩 전·upsert 후 두 번 확인해 그 사이 삭제됐으면 방금 쓴 문서를 지웁니다(`index_insight`도 동일).
- **L5** 자막 전문은 `saved` 체크포인트와 같은 트랜잭션에서 `steps_json`에서 제거되고(저장 후 재시도는 자막을 다시 받지 않음), 작업이 done/error가 되면 `steps_json`은 `{}`로 비웁니다. 보존 정책: 완료·취소 30일, 실패 90일 후 삭제(Worker 스케줄러가 매일 03:30 + 기동 시).
- **L6** 18:00에 Worker가 내려가 있었어도, 시작 시와 매시간 `recover_missed_stock_fetch`가 당일(평일, 18시 이후) 수집을 once 키로 등록합니다(정시 크론·다중 Worker와 중복 없음, `misfire_grace_time` 6시간). 하루 이상 중단되어 빠진 날은 다음 수집의 최근 페이지(약 10거래일)가 채웁니다.
- **L7** 이미 분석한 영상(같은 사용자·video_id)의 신규 제출은 API가 409(`already_analyzed`, 기존 insight_id)로 거부하고, Worker도 LLM 호출 전에 한 번 더 확인합니다. 명시적 재분석(`/insights/{id}/reanalyze`)은 그대로 동작합니다.

**프론트·RAG (L1~L3)**
- **L1** SSE 이벤트에 `id`(=updated_at)를 붙여 재연결 시 `Last-Event-ID` 이후 변경을 재전송. 클라이언트는 재연결 직후 기다리던 작업을 `GET /api/jobs/{id}`로 다시 조회하고 관련 목록을 무효화합니다.
- **L2** 읽음·모두 읽음·삭제의 낙관적 업데이트는 서버 실패 시 스냅샷으로 복구하고, 완료 후 목록을 다시 불러옵니다.
- **L3** RAG 답변·인용 저장을 요청 스레드가 아니라 **백그라운드 답변 스레드**가 수행합니다. 화면을 떠나(연결 종료)도 LLM 호출은 이미 비용이 발생했으므로 끝까지 실행해 저장하고, 돌아오면 대화 기록에 나타납니다. 인용은 `rag_chat_history.citations_json`(v7, ADD COLUMN)에 저장되어 새로고침 후에도 유지됩니다. 프런트는 언마운트 시 요청을 끊지 않고 화면·라우팅 갱신만 중단.

**hidden_videos 격리 (추가 검토)** 확인 결과 사용자별 조회·삭제는 `user_id`로 격리되어 **데이터 유출은 없었으나**, `video_id` 전역 UNIQUE 때문에 다른 사용자가 이미 숨긴 영상은 `INSERT OR IGNORE`로 조용히 무시되어 숨김 기능이 동작하지 않았습니다. 마이그레이션 v8이 `UNIQUE(video_id, user_id)`로 테이블을 재구성합니다(행·id 보존, 한 트랜잭션, 레거시 쿼리와 호환). ADR-016의 제약은 해소되었습니다.

**테스트 (M5·M6)**
- 운영 사본 없이 실행되는 합성 데이터 fixture(`synth_db`)와 `test_review_fixes.py`(하트비트 실패, LeaseLost, 슬롯 분리, SIGTERM·종료·재기동, 보존 정책, 스케줄 복구, 삭제 경쟁, 쿠키·롤백, 허용 목록, 일관성 도구, hidden 격리), 프론트 컴포넌트 테스트(`review.test.tsx`)를 추가했습니다. 운영 사본이 필요한 기존 테스트는 `prod_copy` 마커가 자동 부여되어 `-m "not prod_copy"`로 제외할 수 있고, 사본이 없으면 skip됩니다. 사본 복제본은 테스트 후 즉시 삭제합니다(이전에 220MB씩 쌓여 디스크가 찼음).
- 브라우저 E2E(Playwright 등)는 도입하지 않았습니다. 대신 API 수준 흐름(Worker 연동 포함)과 컴포넌트 테스트로 대체했고, 실제 브라우저 확인은 수동 스모크입니다(한계로 기록).
- **M6** `test_replay_equivalence.py`: 같은 LLM 응답(합성 6종 + 로컬에 있는 live 기록 9건)을 레거시 원본과 신규 서비스에 재생해 파싱 결과가 같고, Worker가 저장한 행·FTS·Chroma 문서·메타데이터가 레거시 `save_insight` 규칙과 같음을 확인합니다(live API 호출 없음). **이것은 응답 이후 경로의 동등성만 증명하며, 분석 품질의 통계적 동등성은 미확정입니다.** id861 GT 커버리지 6/7/6 → 5/4/5(과거 범위 3~9)는 표본 3회로 판단할 수 없어 추가 표본이 필요합니다(BENCHMARK 6.4, 사용자 승인 필요).

## ADR-020 인스타그램 릴스 분석 파이프라인과 비용 가드 (2026-12-19)
- **식별자**: `video_id = "ig:<shortcode>"`. YouTube ID에 `:`가 없어 충돌하지 않으며, 중복 확인·dedupe_key·Chroma 문서 id·삭제 흐름을 그대로 재사용한다. `video_url`은 정규 URL(`/reel/<code>/`), 캡션은 `transcript` 컬럼(FTS 검색 대상), 채널은 `Instagram · @계정`.
- **신규 컬럼** `insights.media_meta_json`(v9, ADD-only): 영상 길이·count_tokens 값·실제 입력/출력/추론 토큰·해상도·오디오 여부.
- **작업 유형 `analyze_reel`**: 중복 → yt-dlp 메타(길이) → 다운로드 → File API 업로드 → count_tokens → (Dry-run/상한) → 생성 1회. 단계 결과는 체크포인트에 저장. `max_attempts=2`(재시도는 재다운로드·재업로드 비용). 인증·차단 오류는 `PermissionError` 계열이라 재시도하지 않는다.
- **count_tokens 한계**: `media_resolution`을 반영하지 못하므로 high일 때 `max(×3, +초당 300토큰)`의 보수적 guard 값으로 상한을 판정한다. system_instruction은 CountTokensConfig로 전달하고 거부되면 본문에 합산한다.
- **Thinking**: 2.5 계열 `thinking_budget`(pro 128/그 외 0), 3.x `thinking_level`(pro LOW/그 외 MINIMAL). thinking 인자 400 오류는 LOW로 1회만 재시도(거부된 요청은 과금 없음).
- **제외 범위**: 재분석(영상 재다운로드 비용)·신문·위키(금융 로직, 호출 1회 추가)는 릴스에서 제외. 릴스는 `wiki_extracted=1`로 저장해 위키 '대기' 집계에 섞이지 않게 한다. Qwen은 영상 입력이 불가해 거부.
- **Frozen 영향 없음**: `analysis_core.py`·`transcript_core.py`·retrieval/rag_agent/wiki는 수정하지 않았다. `_embed_and_upsert`(pipeline.py)만 릴스일 때 `Source: Instagram Reel` 접두와 `source=instagram` 메타데이터를 추가하며 YouTube 값은 동일하다.
- **쿨다운·공유 링크**: 모든 yt-dlp 호출 앞에서 프로세스 내 직렬 쿨다운(기본 5~10초). `/share/` 링크는 인스타 호스트 한정 리다이렉트(최대 4홉)로 shortcode를 푼다.

## ADR-021 통합 자산관리 Phase 1: 시세 수집 엔진 (2026-12-21)
- **범위**: 시세 수집·저장·평가가·관리자 전용 현황 화면까지. 보유자산·계좌·거래는 Phase 2. **주문 관련 API는 구현하지 않는다**(코드의 KIS 허용 목록에 주문 경로 없음).
- **마이그레이션 번호 대역**(`migrate()`는 번호 순서와 무관하게 미적용 버전을 모두 적용): 코어 1–9, 모니터링 10–19, 시세(market) 20–29, 이후 30–. `register()`는 같은 버전에 다른 이름이 오면 `ValueError`로 즉시 실패한다. 미추적 `docs/monitoring/DESIGN.md`가 계획한 v9·v10은 코어 v9(`insights.media_meta_json`)와 충돌하므로 v10·v11로 옮겨야 한다.
- **스키마 v20**(ADD-only, 7개 테이블): provider·asset_class는 DB에 형식만 CHECK하고 허용 여부는 `PROVIDERS`(코드)가 판정 → 공급원 추가에 스키마 변경 없음. FK는 연결 PRAGMA가 OFF(ADR-005)라 트리거로 강제. 가격은 TEXT(Decimal 검증, 지수·NaN·0 거부).
- **가격 모델**: price_type(trade/ask/bid/estimate/reference) · session(regular/close/extended/continuous/none) · as_of_basis(source/session_close/observed) 분리. 원천이 체결 시각을 주지 않으면(KIS 실측) `observed`로 저장하고 시각 비교·순서 판단에 쓰지 않으며 화면에 '추정'을 표시한다.
- **수집 스케줄**: APScheduler가 매분 `calendars.expected_runs`의 예정 슬롯을 once 키(`market:<provider>:<slot>`)로 등록한다. 휴장일·장외에는 슬롯이 없고(장애 판정 제외), 장중 tick은 5분·종가 실행은 2시간 안에서만 따라잡는다. 수집은 전용 market 슬롯 1개에서 직렬 실행하고 영상 분석·주식 슬롯은 market 작업을 가져가지 않는다. 쓰기는 job 리스 확인과 같은 트랜잭션(펜싱).
- **호출 한도**: SQLite 기반 프로세스 간 공유 리미터를 전송 직전에 획득(재시도도 재획득, 429·EGW00201은 모든 프로세스에 벌칙). KIS 실연동에서 신규 키가 0.1초 간격에 EGW00201을 받아 0.5초로 조정했다.
- **KIS 보안**: 호스트·`(method,path)→tr_id` 허용 목록, 리다이렉트 금지, `trust_env=False`. 토큰은 파일(`MARKET_STATE_DIR`, FileLock, 65초 발급 간격, 만료 30분 전 갱신). **앱키는 시세 전용 권한이 아니다** → 잔고 0 계좌·허용 목록·키 비노출로 방어. 로그·예외는 비밀값을 마스킹한다.
- **KREAM**: 자동 수집 보류. 접근 실패 원인은 미확정(curl은 HTTP 500 빈 본문, 브라우저는 정상) — 봇 차단으로 단정하지 않고 우회도 시도하지 않았다.
