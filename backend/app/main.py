from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.routers.auth import router as auth_router
from app.routers.chats import router as chat_router
from app.routers.github import router as github_router
from app.routers.indexing import router as indexing_router
from app.routers.investigation import router as investigation_router
from app.services.chats import recover_chats
from app.services.indexing import recover
from app.services.github_client import GitHubClient, GitHubError


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    engine = create_engine(settings.database_url, pool_pre_ping=True, hide_parameters=True)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        try:
            with app.state.session_factory() as db:
                recover(db, settings)
                recover_chats(db)
            uri = engine.url.set(drivername="postgresql").render_as_string(hide_password=False)
            async with AsyncPostgresSaver.from_conn_string(uri) as saver:
                await saver.setup()
                app.state.checkpointer = saver
                with httpx.Client(timeout=httpx.Timeout(10, connect=3)) as http:
                    app.state.github_client = GitHubClient(http)
                    yield
        finally:
            engine.dispose()

    app = FastAPI(title="ResolveAI", lifespan=lifespan)
    app.state.settings = settings
    app.state.session_factory = sessionmaker(engine, expire_on_commit=False)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.frontend_origin],
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.include_router(auth_router)
    app.include_router(chat_router)
    app.include_router(github_router)
    app.include_router(indexing_router)
    app.include_router(investigation_router)

    @app.exception_handler(GitHubError)
    async def github_error(_: Request, exc: GitHubError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content={"detail": exc.detail}, headers={"Cache-Control": "no-store"})

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
        # FastAPI's default validation details can echo the submitted password.
        errors = [{"loc": error["loc"], "type": error["type"]} for error in exc.errors()]
        return JSONResponse(status_code=422, content={"detail": "Check your entries and try again.", "errors": errors})

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    return app
