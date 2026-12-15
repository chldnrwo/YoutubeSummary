# API 명세 (FastAPI, Step 4)

실행: `uvicorn backend.api.main:app --port 8000` (개발 문서: `/api/docs`, production에서는 비활성)

## 공통 규칙
- **인증**: 세션 쿠키 `ip_session`(httpOnly, SameSite=Lax, 운영 Secure, 30일). 레거시 쿠키 `login_session_id`는 **읽기만** 합니다(ADR-019). 없거나 만료되면 401, `ALLOWED_CHANNEL_IDS`를 지정한 경우 목록에 없는 계정이면 403(비어 있으면 모두 허용). 예외: `/api/auth/*`, `/api/health`.
- **CSRF**: 변경 메서드(POST/PUT/PATCH/DELETE)는 ① Origin(없으면 Referer)이 `PUBLIC_ORIGIN`/`ALLOWED_ORIGINS`에 있어야 하고, ② `X-CSRF-Token` 헤더가 `csrf_token` 쿠키와 같아야 합니다. `csrf_token` 쿠키는 어떤 응답에서든 없으면 발급되며, JS에서 읽을 수 있습니다. 어기면 403.
- **권한**: user_id는 세션에서만 얻습니다. 다른 사용자의 리소스와 존재하지 않는 리소스는 모두 **404**로 응답해 구분하지 않습니다.
- **오류 형식**: `{"detail": "한국어 메시지"}`. 검증 오류는 422.
- **응답**: 1KB 이상이면 gzip. GET JSON에는 약한 ETag를 붙이고, `If-None-Match`가 일치하면 304.
- **장시간 작업**(분석, 재분석, 신문, 시세 수집, 피드 갱신, 위키 재추출)은 즉시 `{job_id, created}`를 반환합니다. 진행 상황은 `/api/jobs/*`로 확인합니다. 같은 작업이 대기·실행 중이면 `created: false`로 기존 job_id를 반환합니다.

## 인증 `/api/auth`
| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/me` | `{authenticated, user?{id,name,profile_image,channel_id,is_admin}, dev_login?, not_allowed?}` |
| GET | `/login` | `{url}` Google 인증 URL과 `oauth_state` 쿠키(10분). redirect_uri는 사이트 루트입니다(레거시 등록값과 동일). |
| POST | `/callback` | `{code, state}`. 프론트가 `/?code&state`를 받아 호출합니다. state 쿠키가 일치해야 하며 1회용입니다. 허용 목록에 없는 채널이면 사용자 행을 만들기 전에 403. 성공하면 `ip_session` 쿠키를 발급합니다. |
| POST | `/logout` | 신규·레거시 쿠키의 세션 행을 모두 삭제하고 두 쿠키를 지움 |
| POST | `/dev-login` | `{user_id}`. `DEV_LOGIN=1`이고 production이 아닐 때만 동작하며, 아니면 404 (E2E용) |

## 분석 목록·상세 `/api/insights`
| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `?bucket=all\|today\|week\|past&cursor&limit(≤200)&q&category` | 본문을 제외한 목록 `{items[{id,video_id,video_url,title,created_at,published_at,category,channel_title,is_read}], next_cursor}`. 정렬은 created_at DESC, id DESC. bucket은 레거시 사이드바 그룹과 같습니다(UTC 24h/7일). |
| GET | `/counts` | `{today, week, past}` |
| GET | `/{id}` | 상세. `analysis_result`(원문, 다운로드용), `display_title`, `display_analysis`(레거시 표시 정규화), `thumbnail_url` 포함 |
| DELETE | `/{id}` | 행·읽음·FTS 삭제 + Chroma 삭제 작업 등록 |
| POST | `/{id}/read`, `/read-all` | 읽음 처리 |
| POST | `/{id}/reanalyze` | `{model: flash-lite\|flash\|qwen}` → job |

## 분석·작업·피드
| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/api/analysis/models` | 사용할 수 있는 모델 옵션(Qwen 키가 있을 때만 qwen 포함) |
| POST | `/api/analysis` | `{url}`(URL 분석: 입력 URL 저장, 메타는 YouTube API/oEmbed, 읽음 처리) 또는 `{video_id}`(피드: 메타는 서버 캐시 사용), `model` → job. 이미 분석한 영상이면 **409** `{detail:{code:"already_analyzed", insight_id, message}}` (다시 분석하려면 `/insights/{id}/reanalyze`) |
| GET | `/api/jobs?active&limit` | 내 작업 목록. 내부 체크포인트(자막, LLM 원문)는 노출하지 않습니다. |
| GET | `/api/jobs/{id}` | `{status: queued\|running\|done\|error\|cancelled, progress, result, error, attempts…}` |
| GET | `/api/jobs/stream` | SSE `event: job`(+`id`=updated_at). 내 작업의 상태 변화를 0.5초 간격으로 보내고, 15초마다 ping. 재연결 시 `Last-Event-ID` 이후 변경을 이어서 전달 |
| POST | `/api/jobs/{id}/cancel` | 대기 중인 작업만 취소 가능, 아니면 409 |
| GET | `/api/feed?days=3\|7\|14\|30` | 캐시를 즉시 반환 `{videos[+status], fetched_at, refresh_job_id, refresh_error}`. 캐시가 없거나 30분이 지났으면 갱신 작업을 자동 등록합니다. 단, 직전 갱신이 30분 안에 실패했다면 등록하지 않고 `refresh_error`를 돌려줍니다(ADR-018). |
| POST | `/api/feed/refresh` | 갱신 작업 |
| POST/DELETE | `/api/feed/hidden`, `/api/feed/hidden/{video_id}` | 숨김/해제 |

## RAG `/api/rag`
| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/sessions` | 대화 목록 |
| DELETE | `/sessions/{id}` | 대화 삭제 |
| GET/DELETE | `/sessions/{id}/messages` | 기록 조회(최근 50) / 비우기 |
| POST | `/ask` | `{query, session_id?, category?(경제\|IT\|문화\|그 외), period?(7d\|14d\|30d)}` → **SSE** `stage(search)` → `stage(answer)` → `delta*` → `done{answer, citations, retrieval_log, confidence, processing_time_ms, session_id}` 또는 `error`. 새 대화면 세션을 만들고(제목은 질문 앞 30자) 기록을 저장합니다. |

## 위키 `/api/wiki`
| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/entities?type&search&period(all\|1d\|3d\|7d\|30d\|90d, 기본 30d)&limit` | 엔터티 목록(언급순) |
| GET | `/entities/{id}` | 상세(별칭, 관련 인사이트·엔터티·종목) + `claims`(최대 500) |
| GET | `/claims?channel&period&sentiment` | 주장 목록(최대 100) |
| GET | `/claim-channels`, `/channels`, `/stats` | 채널 목록, 채널 요약, 추출 상태 |
| POST | `/retry-failed` | 실패한 항목마다 재추출 작업 등록 |
| POST | `/merge` | `{keep_id, remove_id}`. 두 엔터티 모두 내 소유여야 합니다. |

## 주식 `/api`
| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/stocks/search?q` | KRX 종목 검색 |
| GET/POST | `/stocks?type=DAILY\|CONSENSUS` / `{symbol, name?, type, group_id?}` | 관심 종목. name이 없으면 네이버에서 확인합니다. |
| DELETE | `/stocks/{id}` | 종목과 데이터 삭제 |
| GET | `/stocks/{id}/prices?limit`, `/stocks/{id}/consensus`, `/consensus/summary` | 데이터 조회 |
| POST | `/stocks/{id}/fetch`, `/stocks/fetch-all?type` | 수집 작업(일봉 25페이지 / 컨센서스) |
| GET/POST/DELETE | `/stock-groups?type`, `/stock-groups/{id}` | 그룹 |

## 기타 `/api`
| 메서드 | 경로 | 설명 |
|---|---|---|
| GET | `/health` | 상태 |
| GET/POST | `/newspapers` / `{start, end}` | 신문 목록 / 발행 작업(섹션별 체크포인트로 재시도 시 재생성하지 않음) |
| GET | `/summary?days=3\|7\|14\|28&channels=…` | 요약 데이터(`full_text`는 레거시 다운로드 포맷과 동일) |
| GET/PUT | `/settings/factsheet` | 전역 팩트시트(config.json, 레거시와 동일). 모든 사용자의 분석에 영향을 주므로 **PUT은 관리자(`ADMIN_CHANNEL_IDS`)만**, 아니면 403 |
