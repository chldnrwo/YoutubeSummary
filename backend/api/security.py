"""
CSRF·Origin 방어와 ETag (ADR-014)

- 변경 메서드(POST/PUT/PATCH/DELETE)의 /api/* 요청:
    1) Origin(없으면 Referer의 origin)이 허용 목록에 있어야 함 — 둘 다 없으면 거부
    2) `X-CSRF-Token` 헤더 == `csrf_token` 쿠키 (double-submit, 상수 시간 비교)
- `csrf_token` 쿠키가 없는 요청에는 응답에 새 토큰을 발급 (JS가 읽어야 하므로 httpOnly 아님, SameSite=Lax)
- 세션 쿠키는 httpOnly + SameSite=Lax (+ 운영 Secure) → 타 사이트의 fetch/폼 요청에는 토큰을 알 수 없어 차단됨
- GET JSON 응답에 약한 ETag를 붙이고 If-None-Match 일치 시 304 (SSE 제외)
"""
from __future__ import annotations

import hashlib
import secrets
from urllib.parse import urlsplit

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from backend.services.auth import CSRF_COOKIE

UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
CSRF_HEADER = "x-csrf-token"


def _origin_of(request: Request) -> str | None:
    origin = request.headers.get("origin")
    if origin and origin != "null":
        return origin.rstrip("/")
    ref = request.headers.get("referer")
    if ref:
        parts = urlsplit(ref)
        if parts.scheme and parts.netloc:
            return f"{parts.scheme}://{parts.netloc}"
    return None


class SecurityMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, settings):
        super().__init__(app)
        self.settings = settings
        self.allowed = {o.rstrip("/") for o in settings.allowed_origins} | {settings.public_origin.rstrip("/")}

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        cookie_token = request.cookies.get(CSRF_COOKIE)
        if path.startswith("/api/") and request.method in UNSAFE:
            origin = _origin_of(request)
            if origin is None or origin not in self.allowed:
                return JSONResponse({"detail": "허용되지 않은 출처의 요청입니다."}, status_code=403)
            header_token = request.headers.get(CSRF_HEADER, "")
            if not cookie_token or not header_token or not secrets.compare_digest(cookie_token, header_token):
                return JSONResponse({"detail": "CSRF 토큰이 유효하지 않습니다. 페이지를 새로고침해주세요."},
                                    status_code=403)

        response = await call_next(request)

        if not cookie_token:
            response.set_cookie(CSRF_COOKIE, secrets.token_urlsafe(32), httponly=False, samesite="lax",
                                secure=self.settings.cookie_secure, path="/")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        if path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-cache, private")
        return await _with_etag(request, response)


async def _with_etag(request: Request, response: Response) -> Response:
    if request.method != "GET" or response.status_code != 200:
        return response
    if not response.headers.get("content-type", "").startswith("application/json"):
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    etag = ('W/"' + hashlib.blake2b(body, digest_size=12).hexdigest() + '"').encode()
    # raw_headers 유지: Set-Cookie가 여러 개여도 합쳐지지 않도록
    keep = [(k, v) for k, v in response.raw_headers if k.lower() not in (b"content-length", b"etag")]
    if etag.decode() in [t.strip() for t in request.headers.get("if-none-match", "").split(",")]:
        out = Response(status_code=304)
        out.raw_headers = [(k, v) for k, v in keep if k.lower() != b"content-type"] + [(b"etag", etag)]
        return out
    out = Response(content=body, status_code=200)
    out.raw_headers = keep + [(b"content-length", str(len(body)).encode()), (b"etag", etag)]
    return out
