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
- [ ] Step 3: 영속 작업 큐 + Worker + Chroma 동시성
- [ ] Step 4: FastAPI (인증, CSRF, 권한, 라우터)
- [ ] Step 5: React + Vite 프론트엔드
- [ ] Step 6: 동등성·품질·성능 검증
- [ ] Step 7: 배포 준비 문서 (실행 금지)

## 현재 단계
Step 3 시작 전

## 다음 작업
- `backend/services/jobs.py`: jobs 테이블(dedupe_key 부분 UNIQUE, lease, attempts, steps 체크포인트) 마이그레이션 v4
- `backend/core/chroma.py`: Chroma 접근 단일화 (서버 모드 HttpClient 우선, 아니면 filelock + PersistentClient), upsert/delete
- `backend/services/pipeline.py`: analyze_video 단계(transcript→llm→insert+fts→chroma→wiki), reanalyze, delete_index, newspaper, stocks
- `backend/worker.py`: 폴링, 동시 3개, 재시도 분류, 리스 만료 복구, 스케줄러(평일 18:00)

## 서비스 구조 (Step 2)
- `*_core.py`: 원본 바이트 동일(gen_verbatim 생성, 직접 수정 금지) — analysis_core, transcript_core, market_fetch_core, youtube_core
- 신규(사용자 범위 제한): insights, rag_store, newspapers, stocks, youtube, display, analysis(모델 옵션 매핑)
- 원본 재생성·검증: `python -m backend.tools.gen_verbatim`, `python -m backend.tools.check_frozen`

## 테스트 실행
- `PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest` (backend/tests만 수집. tests/는 live 실험 스크립트라 제외)

## 미해결 이슈 / 메모
- wiki.get_all_claims 383ms(53k 주장 집계) → 신규 API에서 날짜 인덱스 우선 쿼리로 최적화
- requirements.txt 버전이 고정되어 있지 않음(chromadb 등) → Step 7에서 lock 파일 검토
- 운영 Python 버전 미확인(3.12 이상이어야 retrieval.py가 동작)

## 커밋 로그
- (Step 0) 6a9e7a3 docs: 마이그레이션 문서 및 성능·품질 기준선
- (Step 1) d684edc perf(db): WAL·인덱스·1회성 스키마 마이그레이션
- (Step 2) refactor: 비UI 로직을 backend/services로 분리 (로직 무변경)
