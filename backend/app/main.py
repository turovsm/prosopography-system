from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import Settings, get_settings
from app.core.container import AppContainer
from app.core.logging import configure_logging
from app.presentation.api.exception_handlers import register_exception_handlers
from app.presentation.api.v1.router import api_router


def create_app(
    settings: Settings | None = None,
    container: AppContainer | None = None,
) -> FastAPI:
    cfg = settings or get_settings()
    configure_logging(cfg.app)

    owns_container = container is None
    app_container = container or AppContainer(cfg)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if owns_container:
            await app_container.startup()
        try:
            yield
        finally:
            if owns_container:
                await app_container.shutdown()

    docs_url = f"{cfg.server.api_v1_prefix}/docs" if cfg.server.docs_enabled else None
    redoc_url = f"{cfg.server.api_v1_prefix}/redoc" if cfg.server.docs_enabled else None
    openapi_url = f"{cfg.server.api_v1_prefix}/openapi.json" if cfg.server.docs_enabled else None

    application = FastAPI(
        title=cfg.app.name,
        version=cfg.app.version,
        debug=cfg.app.debug,
        lifespan=lifespan,
        docs_url=docs_url,
        redoc_url=redoc_url,
        openapi_url=openapi_url,
    )
    application.state.container = app_container

    # noinspection PyTypeChecker
    application.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.server.cors_origins,
        allow_credentials=cfg.server.cors_allow_credentials,
        allow_methods=cfg.server.cors_allow_methods,
        allow_headers=cfg.server.cors_allow_headers,
    )

    register_exception_handlers(application)
    application.include_router(api_router, prefix=cfg.server.api_v1_prefix)
    return application


app = create_app()
