# 마이그레이션 진행 상황

> 새 세션에서 재개할 때: 이 문서 → `DECISIONS.md` → `git log --oneline main..HEAD` 순으로 읽고 "다음 작업"부터 진행합니다.
> 계획 원본: `C:\Users\chldn\.claude\plans\elegant-humming-eich-of-e8050ead-0575-4455-93f6-3355573b504f.md`

## 금지 사항 (별도 승인 전까지)
- main 병합, `git push`, 운영 서버 배포 금지
- Frozen 영역(ADR-002) 변경 금지
- 운영 원본 데이터 사용 금지 → `data/test/` 사본만 사용
- live Gemini 호출은 Step 0과 Step 6에서만 (분석 최대 9회, RAG 최대 15개)

## 환경
- Python: `.venv/Scripts/python.exe` (3.12). 재생성: `python -m uv venv .venv --python 3.12` 후 `python -m uv pip install --python .venv/Scripts/python.exe -r requirements.txt -r requirements-dev.txt`
- 환경변수: `PYTHONUTF8=1` 권장 (Windows cp949 콘솔 문제)
- 테스트 데이터: `data/test/insights.db`, `data/test/chroma_db/` (사용자가 넣은 원본 사본 `tests/insights.db`, `tests/chroma_db`에서 복제. 손대지 않음)
- `config.json`: 로컬 실제 키 (커밋 금지, gitignore)

## 단계 체크리스트
- [x] Step 0: 문서 뼈대, 레거시 로더, 앱 자체 지연 기준선, live 품질 기준선
- [x] Step 1: DB 계층 (WAL, 인덱스, 1회성 스키마 마이그레이션, 위키 결정적 정렬) — 위키 10.5s→0.6s
- [x] Step 2: 서비스 계층 분리 + Frozen 검사 도구 (ADR-008~010)
- [x] Step 3: 영속 작업 큐 + Worker + Chroma 동시성 (ADR-011~013)
- [x] Step 4: FastAPI (인증, CSRF, 권한, 라우터, RAG SSE) (ADR-014~016, docs/migration/API.md)
- [x] Step 5: React + Vite + TanStack Query 프론트엔드 (ADR-017~018)
- [x] Step 6: 동등성·품질·성능 검증 (BENCHMARK.md 6절)
- [x] Step 7: 배포 준비 문서·파일 초안 (deploy/, RUNBOOK.md) — 적용은 승인 대기

## 현재 단계
**Step 0~7 완료 + 독립 리뷰 보완(Step 8) 완료. 사용자 승인 대기** (main 병합·push·운영 배포는 승인 전 금지)

## Step 8: 독립 리뷰 보완 (Critical 0 / High 5 / Medium 6 / Low 8) — 상세: DECISIONS ADR-019
- [x] H1 의존성 분리·고정 · H2 deploy.yml 수동 실행 전용 + ci.yml · H3 쿠키 분리(`ip_session`) · H4 하트비트·LeaseLost · H5 주식 전용 슬롯
- [x] M1 CSP · M2 종료 유예/TimeoutStopSec · M3 상호 배타(`Conflicts=`)+`check_consistency` 도구 · M4 재시도 분류 · M5 합성 데이터 테스트 · M6 응답 재생 테스트(품질 동등성은 **미확정**으로 기록)
- [x] L1 SSE 재연결 · L2 낙관적 업데이트 복구 · L3 RAG 저장·인용 · L4 삭제 경쟁 · L5 보존 정책 · L6 스케줄 복구 · L7 중복 제출 방지 · L8 허용 목록·관리자
- [x] hidden_videos 격리(v8) 확인·수정 / RAG 첫 토큰은 범위 밖(검색 로직 무변경)
- 검증: backend 117 테스트 통과(운영 사본 없이 87개), 프론트 vitest 19개·typecheck·build 통과, check_frozen 48개 동일
- **사용자 설정 필요(운영 전환 전)**: `ADMIN_CHANNEL_IDS`(비면 팩트시트 수정 불가), 선택: `ALLOWED_CHANNEL_IDS`(비면 모두 허용, Google 동의 화면 제한에 위임), GitHub `production` 환경 Required reviewers
- 한계: 브라우저 E2E는 없음(컴포넌트·API 테스트로 대체). requirements는 직접 의존성만 고정(전이 lock 아님)

## 승인이 필요한 결정
1. main 병합 여부와 시점: 이 브랜치의 deploy.yml은 수동 실행 전용이라 병합이 배포를 일으키지 않음(단, 병합 전 main의 구 정의는 push 시 자동 배포 — RUNBOOK 0절)
2. 운영 전환 실행: RUNBOOK 1~5절. 서버 Python 3.12 확인 필요
3. (선택) id861 품질 표본 추가 측정: live 분석 호출 추가 필요 (BENCHMARK 6.4)
4. (선택) RAG 첫 토큰 개선: Frozen 검색 흐름 변경이 필요해 이번 범위 밖

## Step 6 결과 요약 (상세: BENCHMARK.md 6절)
- 목표 달성: 메뉴 전환 p95 72ms(캐시 히트), 위키 122ms(레거시 10.5s), 제출 블로킹 2.9ms, 동시 5명 오류 0건, 레거시 호환(신규 DB에서 레거시 전 메뉴 오류 0건)
- 미달·판단 필요:
  - RAG 첫 토큰 3.75s(목표 3s): Frozen 검색 흐름의 외부 LLM 2회가 대부분이라 범위 밖
  - id861 GT 커버리지 표본(이전 6/7/6 → 이후 5/4/5): 요청 바이트 동일, LLM 변동으로 판단. 추가 표본(live 호출)은 사용자 승인 필요
- 도구: `backend.bench.app_latency`(신규 서버 지연·동시 사용자), `quality_baseline --impl new`(Worker와 같은 경로, RAG 스트리밍 TTFT), `legacy_apptest --src-db`(데이터 호환)

## 프론트엔드 (Step 5)
- 구조: `frontend/src/{api(client·hooks·types), lib(jobs·format), components, pages, styles}`
- 실행(개발): Chroma 서버 → API → Worker → Vite. API·Worker가 함께 Chroma를 쓰므로 로컬에서도 서버 모드 필요(ADR-011)
  - `chroma run --path <사본>/chroma_db --host 127.0.0.1 --port 8001`
  - `PYTHONUTF8=1 DEV_LOGIN=1 CHROMA_HOST=127.0.0.1 INSIGHT_DB_PATH=<사본>/insights.db CHROMA_PATH=<사본>/chroma_db uvicorn backend.api.main:app --port 8000`
  - 같은 환경변수로 `python -m backend.worker --no-scheduler`, 그리고 `npm --prefix frontend run dev` → http://localhost:5173 (🧪 개발용 로그인)
- 검사: `npm --prefix frontend run typecheck`, `npm --prefix frontend test`(vitest 10), `npm --prefix frontend run build`
- 번들(gzip): 첫 화면 react 65KB + app 9KB + css 3KB. 화면별 1~4KB 지연 로드(메뉴 hover·유휴 시 미리 로드), 마크다운 51KB는 본문 표시 시 로드

## API (Step 4)
- 명세: docs/migration/API.md, 테스트: backend/tests/test_step4_api.py (CSRF, 401, 교차 사용자 404, OAuth mock, 레거시 세션 호환, Worker 연동, RAG SSE 동등성, 위키 동등성)

## 작업 큐·Worker (Step 3)
- 실행: `python -m backend.worker [--concurrency 3] [--once] [--no-scheduler]`
- 작업 유형: analyze_video, reanalyze, index_insight, delete_index, extract_wiki, generate_newspaper, fetch_stock, scheduled_stock_fetch (`pipeline.HANDLERS`)
- Chroma 운영: `chroma run --path <dir> --host 127.0.0.1 --port 8001` + `CHROMA_HOST=127.0.0.1 CHROMA_PORT=8001`

## 서비스 구조 (Step 2)
- `*_core.py`: 원본 바이트 동일(gen_verbatim 생성, 직접 수정 금지) — analysis_core, transcript_core, market_fetch_core, youtube_core
- 신규(사용자 범위 제한): insights, rag_store, newspapers, stocks, youtube, display, analysis(모델 옵션 매핑)
- 원본 재생성·검증: `python -m backend.tools.gen_verbatim`, `python -m backend.tools.check_frozen`

## 테스트 실행
- `PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest` (backend/tests만 수집. tests/는 live 실험 스크립트라 제외)

## 미해결 이슈 / 메모
- 피드 썸네일 등 외부 이미지는 i.ytimg.com 직접 로드(preconnect). Nginx CSP 작성 시 허용 필요
- wiki.get_all_claims 383ms(53k 주장 집계) → 신규 API에서 날짜 인덱스 우선 쿼리로 최적화
- requirements.txt는 직접 의존성을 고정함(ADR-019). 전이 의존성 lock은 필요 시 별도
- 운영 Python 버전 미확인(3.12 이상이어야 retrieval.py가 동작)
- 병행 운영 중 레거시 재분석·삭제는 FTS를 다시 어긋나게 함(ADR-013) → 런북에 명시
- 로컬 Chroma 모드는 단일 프로세스 전용(ADR-011). 운영은 chroma 서버 유닛 필요
- hidden_videos: v8에서 (video_id, user_id) 복합 UNIQUE로 해소(ADR-019)
- 새 세션 쿠키는 httpOnly → 병행 운영 중 레거시 UI는 별도 로그인(ADR-014)

## 인스타그램 릴스 분석 (feat/instagram-reel, 2026-12-19)
- 구현: `services/instagram.py`(정규화·yt-dlp·쿨다운·/share/), `services/reel_analysis.py`(프롬프트·count_tokens·생성), `pipeline.handle_analyze_reel`, 마이그레이션 v9, API(`high_res`/`dry_run`), 프론트 URL 감지·옵션·결과 안내. 설계 근거는 DECISIONS ADR-020, 운영 절차는 README '인스타그램 릴스 분석'.
- 검증: `backend/tests/test_instagram_reel.py`(mock), `frontend/src/__tests__/instagram.test.ts`·`urlanalysis.test.tsx`. **실제 인스타 다운로드·Gemini 호출은 미검증** — 사용자가 로컬에서 dry-run 1건 → 실제 1건으로 확인 필요.
- 배포: main 병합·push 전 사용자 승인 필요(main 병합=자동 배포 아님, 수동 deploy 워크플로). 서버에는 `pip install -r requirements.txt`, cookies.txt 배치, env 값 추가 필요. `frontend/dist` 갱신 포함.
## 커밋 로그
- (Step 0) 6a9e7a3 docs: 마이그레이션 문서 및 성능·품질 기준선
- (Step 1) d684edc perf(db): WAL·인덱스·1회성 스키마 마이그레이션
- (Step 2) 61c3d6b refactor: 비UI 로직을 backend/services로 분리 (로직 무변경)
- (Step 3) 5589ebf feat(worker): SQLite 영속 작업 큐·Worker·Chroma 단일 소유자
- (Step 4) e738fea feat(api): FastAPI 인증·CSRF·권한·라우터·RAG 스트리밍
- (Step 5) 9a8fa9f feat(web): React+Vite+TanStack Query 프론트엔드
- (Step 6) 8ce7a08 test: 마이그레이션 검증 결과
- (Step 7) fe006b7 docs(deploy): 배포 파일 초안·전환 런북
- (Step 8) 2aa1e54 fix: 독립 코드 리뷰 보완 (ADR-019)
