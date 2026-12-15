# API 명세 (FastAPI)

Step 4에서 작성합니다. 공통 규칙:
- 모든 `/api/*`는 세션 쿠키 `login_session_id`가 필요합니다(없으면 401). 단, `/api/auth/*`와 `/api/health`는 예외입니다.
- 변경 메서드(POST/PUT/PATCH/DELETE)는 `X-CSRF-Token` 헤더가 `csrf_token` 쿠키와 같아야 하고, Origin이 허용 목록에 있어야 합니다.
- 리소스는 세션 사용자 소유만 조회됩니다. 타 사용자 리소스에 접근하면 404를 반환합니다.
