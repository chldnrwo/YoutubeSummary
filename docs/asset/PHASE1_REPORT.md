# 통합 자산관리 Phase 1 — 시세 수집 엔진 보고서

브랜치 `feat/asset-market` (로컬 커밋만, main 병합·push·배포·운영 DB 원본 변경 없음). 작성일 2026-12-21.

## 1. 현황 분석
- 기반: FastAPI + SQLite(WAL) + 영속 작업 큐 Worker + React. 큐의 `enqueue(dedupe_key, once)`·리스·펜싱, Worker 슬롯 분리, `register()/migrate()`, `admin_user`를 그대로 재사용했다. 신규 의존성 없음.
- 발견한 충돌: 코어 v9(`insights.media_meta_json`)가 이미 있는데 미추적 `docs/monitoring/DESIGN.md`가 v9·v10을 계획한다. 이전에는 `register()`가 같은 번호를 조용히 무시해 모니터링 v9가 **누락**될 뻔했다. 지금은 `ValueError`로 즉시 실패하고, 번호 대역을 ADR-021로 예약했다(코어 1–9, 모니터링 10–19, 시세 20–29). **모니터링 설계는 v10·v11로 옮겨야 한다**(사용자 문서라 수정하지 않았다).

## 2. 구조
`backend/market/`(models·redact·calendars·ratelimit·http·store·engine·valuation·kis_token·runner·cli, `providers/` 6종) + `api/routers/market.py`(관리자 전용) + `frontend/src/pages/Market.tsx`. 상세는 ADR-021.
- 공급원 추가 = 모듈 1개 + `PROVIDERS` 1줄(스키마·엔진 무수정, 가짜 공급원 테스트로 검증).
- 수집은 전용 market 슬롯 1개에서 직렬 실행하고, 스케줄은 `expected_runs` 슬롯을 once 키로 등록한다(휴장일 제외, 놓친 종가 2시간 따라잡기).
- 주문 관련 API는 구현하지 않았다.

## 3. 공급원별 검증 (Mock과 실연동을 구분)
| 공급원 | Mock 테스트 | 실연동 | 비고 |
|---|---|---|---|
| KIS 국내(삼성전자·KODEX 200) | 통과 | **통과**(사용자 실행, rt_cd=0) | 응답에 체결 시각 필드 없음 → `observed` |
| KIS 해외(AAPL/NAS) | 통과 | **통과**(휴장일 호출) | 폐장 후 `last`가 정규장 종가인지 애프터마켓가인지 **미검증** |
| Upbit | 통과 | **통과**(KRW-BTC·ETH, 무인증) | |
| Frankfurter | 통과 | **통과**(USD/KRW·JPY/KRW, 무인증) | 주말 요청 시 직전 영업일 기준일 반환 확인 |
| CardMochi(일본판) | 통과 | **미실시**(사용자 판단: 일본판 불필요) | 코드는 남겨 두었고 키 없이는 '인증정보 없음'으로 건너뜀 |
| 수동 입력 | 통과 | 해당 없음 | 한국판 박스용. 가격 유형 필수, 과거 시각은 409 |
| KREAM | — | **자동 수집 보류** | 아래 참조 |

- KREAM: curl과 조사 도구는 HTTP 500 빈 본문, 내장 브라우저는 정상 로드. **원인은 미확정**(봇 차단·헤더 요건·서버 오류를 구분할 수 없음). 우회(헤더 위장·브라우저 자동화·내부 API 분석)는 시도하지 않았다.
- KIS 실연동에서 처음 호출이 EGW00201(호출 한도 초과)을 받아 간격을 0.1초 → 0.5초로 늘렸다(재시도 후 성공).

## 4. 비용·한도
| 공급원 | 비용 | 한도와 코드의 상한 |
|---|---|---|
| KIS | 무료 | 실전 초당 약 20건 — 0.5초 간격(공유 리미터), 실행당 200건 상한. 토큰 발급은 알림톡 발송, 65초 간격 |
| Upbit | 무료 | 초당 10건 — 0.125초 간격, 종목 50개 묶음 1회 |
| Frankfurter | 무료 | 일 500건 상한, 하루 2회 수집 |
| CardMochi | 무료 플랜 | 월 5,000·일 200·분 10, 세트 읽기 월 50 — 일 150·월 40 상한, `/meta` 동일 시 호출 생략 |
LLM 호출은 없다.

## 5. 코드·테스트
- 시세 테스트: M1 74 · M2 10 · M3 19(모두 Mock) · M4 13 · M5 9 = 125개. 기존 `test_step1_db`는 신규 빈 테이블 7개를 허용하도록 수정.
- 전체 회귀: `pytest backend/tests -m "not live"` 272개 전부 통과(기준선 147개 + 신규 125개), 실패 0
- `check_frozen`: 48개 항목 main과 동일. 프론트 vitest 7파일 29개, `npm run build` 성공(`frontend/dist` 갱신 커밋).
- 마이그레이션은 사본에서만 검증했고 `data/test/insights.db` 해시는 전후 동일(`9f526d5f…`).

## 6. 사용자 조치
1. 운영 반영 전: `deploy/insight.env.example`의 `KIS_APP_KEY/SECRET/ENV`, `MARKET_STATE_DIR`(권한 700) 설정. 키는 서버 env 파일에만 둔다.
2. KIS 앱키는 **조회 전용 권한이 아니다**(주문도 가능). 잔고 0 계좌 + 코드 허용 목록 + 키 비노출로 방어하며, 유출이 의심되면 즉시 재발급한다.
3. 개발 PC 정리(실연동 때 쓴 환경변수·임시 인터프리터): 
   `Remove-Item Env:KIS_APP_KEY, Env:KIS_APP_SECRET, Env:KIS_ENV, Env:PYTHONPATH, Env:CARDMOCHI_API_KEY -ErrorAction SilentlyContinue` 후 `data\py312`·`data\market_state`를 삭제해도 된다(둘 다 gitignore 대상).
4. 모니터링 설계의 마이그레이션 번호를 v10·v11로 이동.
5. (미국 종가 확정용) 평일 폐장 직후와 1~2시간 뒤에 `check kis --live`를 돌려 `last`가 바뀌는지 확인.
6. main 병합·배포는 별도 승인 후에만 진행한다.

## 7. 유지보수 리스크
- **휴장일 목록**(KRX·NYSE 2026–2027 정적)은 연 1회 갱신해야 한다. 범위를 벗어나면 `/status`와 화면에 경고가 뜬다. KRX 세션 시간 09:00–15:30은 공식 확인 전.
- KIS 한도·tr_id·응답 필드 변경, `intstock-multprice`·`price-detail`은 응답 필드를 검증하지 못해 **미구현**(종목별 `inquire-price` 사용).
- 해외 장외 응답 의미 미검증 → 폐장 후 60분 안의 응답만 종가로 저장하고 그 밖은 건너뛴다.
- 직전 성공이 간격의 절반 이내이면 건너뛰는 규칙은 구현하지 않았다(once 키와 5분 유예로 큐 적체가 생기지 않음).
- CLI `collect`·`fx-history` 하위 명령은 만들지 않았다(API `POST /collect`, `GET /fx`로 대체).
- CardMochi를 쓰게 되면 비상업용 약관과 "Prices from CardMochi" 표기를 지켜야 한다(화면에 표기 포함).
- Frankfurter는 무보증 무료 API다.

## 8. 한국판 포켓몬 박스 후보 공급원(조사만, 미구현)
| 후보 | 판단 |
|---|---|
| PriceCharting | eBay 낙찰가 기반이나 Cloudflare 챌린지, API는 유료(월 약 49달러, 미확인). 한국판 지원 불확실 |
| eBay Browse API | 판매 호가만 제공(낙찰가 아님) |
| 포케폴리오 데이터 API | 한국 단일 카드 중심, 월 79,000원, 박스 지원 미확인 |
| 네이버 쇼핑 | API Hub에서 확인되지 않음 |
| 번개장터·중고나라 | 공식 API 없음 |
| KREAM | 자동 수집 보류(위 3절) |
→ 현재는 **수동 입력**(가격 유형·기준 시각 필수)이 유일한 안전한 경로다.

## 9. Phase 2 제안
계좌·보유 수량(귀속 비율)·거래 원장(실제 환전 체결가), 순자산 일별 스냅샷(기준환율 `date ≤ D` 조인으로 KRW 환산, 사용한 기준일 표시), 일본·홍콩 시장 활성화(달력·EXCD 표 행 추가), 해외 종목 검색, 한국판 박스 공급원 재평가.
