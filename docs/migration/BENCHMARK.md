# 성능·품질 측정 기록

평가 원칙: **애플리케이션 자체 지연**(외부 API를 mock 처리하거나 호출하지 않은 상태)으로 목표 달성 여부를 판정합니다. **외부 API 지연**(Gemini, 임베딩, YouTube, 네이버)은 따로 기록합니다.

## 측정 환경
- 로컬 Windows 10, Python 3.12.16(`.venv`), Streamlit 1.68, chromadb 1.5.9
- 데이터: 운영 사본 `data/test/` (insights 3,736 / wiki_claims 53,300 / Chroma 임베딩 7,814)

## 1. 레거시 앱 자체 지연 (Step 0, 2026-12-15)
도구: `python -m backend.bench.legacy_apptest --repeat 5` (Streamlit AppTest, 서버 측 스크립트 실행 시간, 외부 API 미호출)
원본: `baseline/legacy_app_latency.json`

| 항목 | p50 | p95 |
|---|---|---|
| 초기 렌더 (콜드 / 웜) | 752ms (웜) | 5,759ms (콜드: 모듈 import 포함) |
| 사이드바 분석 항목 클릭 | 564ms | 568ms |
| 메뉴 전환 전체 | 424ms | 10,474ms |
| 메뉴: 위키 | 10,474ms | 10,742ms |
| 메뉴: 요약 데이터 | 788ms | 855ms |
| 메뉴: 구독 피드 (웜 캐시) | 481ms | 494ms |
| 메뉴: 주식 / 컨센서스 / 신문 / RAG | 401~429ms | 410~476ms |
| 메뉴: URL 분석 | 242ms | 336ms |

참고: 브라우저 측 렌더링, WebSocket 왕복, CookieManager iframe 시간은 포함되지 않았습니다. 실제 체감 시간은 이보다 깁니다.

## 2. 레거시 외부 API 지연 (Step 0, live)
| 항목 | 값 |
|---|---|
| 분석 1건 (gemini-3.5-flash-lite, 자막 2~5만 자) | p50 8.8~12.7s |
| RAG 1질의 (질의 분석 → 임베딩 → 리랭크 → 답변) | p50 5.05s, 최대 6.18s, 스트리밍 없음 |
| 구독 피드 콜드 로딩 | 채널 수 × YouTube API 3회 순차 호출 (측정 생략, 할당량 보호) |

## 3. 품질 기준선 (Step 0, live, 레거시 코드)
도구: `python -m backend.bench.quality_baseline --label before --impl legacy`
요약: `baseline/before_summary.json`. 원본 출력은 `data/baseline/before/`(gitignore).

| 골든셋 | 실행 | 제목 파싱 | Part 헤딩(최소) | 핵심 지표(중앙값) |
|---|---|---|---|---|
| id861 (반도체·메모리, 48k자) | 3 | 100% | 3 | GT 60%, 테마 3/4 |
| alsangmu (eWbLdwLtixU, 30k자) | 3 | 100% | 3 | 9개 중 8개 항목 보존 (88.9%) |
| id1718 (22k자) | 3 | 100% | 3 | 수치 언급 30개 |

RAG: 15개 질의 모두 답변을 생성했습니다. 질의별 hybrid top30과 rerank top5는 `data/baseline/before/rag.json`에 있습니다.

## 4. 목표 (Step 6에서 판정, 앱 자체 지연 기준)
| 지표 | 목표 |
|---|---|
| 메뉴 전환 p95 (캐시 히트) | < 200ms |
| 클릭 반응 p95 | < 300ms |
| 위키 첫 화면 | < 500ms |
| URL 분석 제출 시 UI 블로킹 | 0 (즉시 job_id 반환) |
| RAG 첫 토큰 (live, 참고) | < 3s |
| 품질 | 위 3절의 지표가 기준선과 동등 이상 |

## 5. Step 1 결과: DB 인덱스·통계만 적용 (레거시 앱, 코드 변경 없음)
도구: `legacy_apptest --repeat 5 --fresh --migrate` → `baseline/legacy_app_latency_step1.json`

| 항목 | Step 0 p50 / p95 | Step 1 p50 / p95 |
|---|---|---|
| 메뉴 전환 전체 | 424 / 10,474ms | 335 / 600ms |
| 메뉴: 위키 | 10,474 / 10,742ms | 600 / 657ms |
| 메뉴: 요약 데이터 | 788 / 855ms | 522 / 561ms |
| 사이드바 항목 클릭 | 564 / 568ms | 366 / 468ms |
| 초기 렌더(웜) | 752ms | 639ms |

쿼리 단위 (운영 사본):

| 쿼리 | 이전 | 이후 |
|---|---|---|
| wiki.get_channel_summary (채널 68개, N+1) | 8,049ms | 21ms |
| wiki.get_wiki_entities(limit 500) | 1,003ms | 38ms |
| 사이드바 목록 (insights 3,736건) | 110ms | 7ms |
| wiki.get_all_claims(limit 100) | 234ms | 383ms (집계 쿼리 특성. 신규 API에서 별도로 최적화) |

남은 지연(약 300ms)은 Streamlit 전체 리런 자체의 비용입니다. 이것은 Step 4~5의 구조 전환으로 해결합니다.

## 6. 마이그레이션 후 측정
(Step 6에서 기록)
