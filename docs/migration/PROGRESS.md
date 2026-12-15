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
- [ ] Step 1: DB 계층 (WAL, 인덱스, 1회성 스키마 마이그레이션, 위키 N+1 해소)
- [ ] Step 2: 서비스 계층 분리 + Frozen 검사 도구
- [ ] Step 3: 영속 작업 큐 + Worker + Chroma 동시성
- [ ] Step 4: FastAPI (인증, CSRF, 권한, 라우터)
- [ ] Step 5: React + Vite 프론트엔드
- [ ] Step 6: 동등성·품질·성능 검증
- [ ] Step 7: 배포 준비 문서 (실행 금지)

## 현재 단계
Step 1 시작 전

## 다음 작업
- `backend/core/db.py`, `backend/core/config.py`, `backend/core/migrations.py` 작성
- 위키 조회의 N+1 쿼리 해소(`wiki.get_channel_summary` 등). 추출 로직은 Frozen

## 미해결 이슈 / 메모
- 레거시 위키 메뉴 전환에 10.5초가 걸림 → Step 1에서 원인 쿼리를 프로파일링
- requirements.txt 버전이 고정되어 있지 않음(chromadb 등) → Step 7에서 lock 파일 검토
- 운영 Python 버전 미확인(3.12 이상이어야 retrieval.py가 동작)

## 커밋 로그
- (Step 0) docs: 마이그레이션 문서 및 성능·품질 기준선
