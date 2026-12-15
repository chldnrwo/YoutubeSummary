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

