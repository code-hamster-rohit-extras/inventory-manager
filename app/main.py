"""Puts the web application together. Run it with ``uvicorn app.main:app``; on Vercel, api/index.py does so."""
from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES, GZipMiddleware
from starlette.staticfiles import StaticFiles

from . import assets, config, security
from .middleware import RequestMiddleware, VercelPathRestoreMiddleware
from .routes import auth, catalog, errors, intake, pages, sales, sharing, stock, system
from .sharing import SharingRegistry
from .store.tenants import TenantManager

log = logging.getLogger(__name__)

VERSION = "4.0.0"
_COMPRESSED_ALREADY = (*DEFAULT_EXCLUDED_CONTENT_TYPES, "application/pdf", "image/heic")


def _configure_logging() -> None:
    level = logging.getLevelNamesMapping().get(config.LOG_LEVEL, logging.INFO)
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for chatty in ("httpx", "google_genai", "PIL"):
        logging.getLogger(chatty).setLevel(max(level, logging.WARNING))


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    yield
    app.state.tenants.shutdown_all()  # sends what has not reached Drive yet


def create_app() -> FastAPI:
    _configure_logging()
    if problem := security.setup_problem():
        log.error(problem)
    app = FastAPI(
        title="Inventory Manager", version=VERSION, lifespan=_lifespan, redoc_url=None,
        docs_url=None if config.IS_VERCEL else "/docs", openapi_url=None if config.IS_VERCEL else "/openapi.json",
    )
    app.state.tenants = TenantManager()
    app.state.sharing = SharingRegistry(app.state.tenants.master_drive)
    errors.install(app)
    for module in (auth, system, catalog, intake, stock, sales, sharing, pages):
        app.include_router(module.router)
    app.mount("/assets", assets.VersionedFiles())
    app.mount("/static", StaticFiles(directory=assets.STATIC_DIR))
    # The last one added is the first to see a request.
    app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5, exclude_content_types=_COMPRESSED_ALREADY)
    app.add_middleware(RequestMiddleware)
    app.add_middleware(VercelPathRestoreMiddleware)
    return app


app = create_app()
