"""
FastAPI 앱

실행(개발): uvicorn backend.api.main:app --port 8000   (+ python -m backend.worker, + npm --prefix frontend run dev)
- 동기 I/O(SQLite·SDK)는 `def` 핸들러로 스레드풀에서 실행
- 정적 프론트: 개발은 Vite 프록시, 배포는 Nginx가 frontend/dist 서빙 (FRONTEND_DIST 지정 시 여기서도 서빙)
"""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from backend.api.routers import analysis, auth, insights, market, misc, rag, stocks, wiki
from backend.api.security import SecurityMiddleware
from backend.core.bootstrap import bootstrap
from backend.core.config import Settings, get_settings


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        bootstrap(settings)
        yield

    app = FastAPI(title="Insight Pipeline API", version="2.0.0", lifespan=lifespan,
                  docs_url=None if settings.is_production else "/api/docs", redoc_url=None,
                  openapi_url=None if settings.is_production else "/api/openapi.json")
    app.state.settings = settings
    app.add_middleware(SecurityMiddleware, settings=settings)
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    for r in (auth, insights, analysis, rag, wiki, stocks, market, misc):
        app.include_router(r.router)

    dist = os.environ.get("FRONTEND_DIST")
    if dist and Path(dist).is_dir():
        app.mount("/assets", StaticFiles(directory=Path(dist) / "assets"), name="assets")

        root = Path(dist).resolve()

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            f = (root / path).resolve()
            ok = path and f.is_file() and f.is_relative_to(root)  # 경로 이탈 방지
            return FileResponse(f if ok else root / "index.html")

    return app


app = create_app() if os.environ.get("INSIGHT_API_NO_AUTOCREATE") != "1" else None
