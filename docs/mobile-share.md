# 모바일 사용 · 인스타/유튜브 공유로 URL 자동 입력

공유로 열리면 URL 분석 화면 입력칸에 URL만 채워집니다. **🚀 분석 시작은 직접 누릅니다**(자동 시작 없음).
진입 규칙: 사이트 루트에 `?url=` / `?text=` / `?title=` 중 하나로 넘어오면 그 안의 첫 YouTube·Instagram URL을 추출합니다
(인스타 공유 문구에 설명+링크가 섞여 있어도 링크만 뽑음). 로그인이 필요하면 로그인 후에도 유지됩니다(localStorage `pending-share-url`).

## Android (PWA 공유 대상)
1. Chrome으로 https://insightpipeline.duckdns.org 접속 → 메뉴(⋮) → **앱 설치** (또는 홈 화면에 추가).
2. 인스타 릴스 → 공유 → 공유 시트에서 **Insight Pipeline** 선택. (목록에 없으면 "더보기"에서 찾거나 설치 후 Chrome을 한 번 재시작)
3. 앱이 열리고 URL이 입력칸에 채워집니다 → 🚀 분석 시작.

## iPhone (단축어)
iOS는 웹앱을 공유 대상으로 지원하지 않아 단축어를 하나 만듭니다.
1. **단축어** 앱 → ➕ 새 단축어 → 이름 `Insight 분석`.
2. 상세(ⓘ) → **공유 시트에서 보기** 켜기, 허용 유형은 **URL**과 **텍스트**만 선택.
3. 동작 추가: **URL 인코딩** (입력: `단축어 입력`).
4. 동작 추가: **URL 열기** → `https://insightpipeline.duckdns.org/?url=` 뒤에 앞 단계의 `URL 인코딩된 텍스트` 변수를 붙임.
5. 인스타 릴스 → 공유 → **Insight 분석** → Safari(또는 홈 화면에 추가한 앱)에서 URL이 채워집니다.

## 서버 반영
`frontend/dist`를 커밋했으므로 서버에서 `git pull`만 하면 됩니다(nginx 설정 변경 없음).
manifest/아이콘/`sw.js`는 dist 루트에 복사되어 `try_files $uri`로 그대로 서빙됩니다.
