"""Local API factory. The default analyzer is fake and offline."""

from contextlib import asynccontextmanager, ExitStack
from copy import copy
from dataclasses import is_dataclass, replace

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from .api import router
from .report_api import router as report_router
from .photo_content import router as content_router
from .images import ImageStore, ImageStorageUnavailable
from .image_storage import PhotoContent
from .storage.runtime import compose_image_store
from .domain import InvalidDomainData, TransitionConflict
from .inference import PhotoAnalyzer
from .runtime import compose_analyzer
from .repository import NotFound
from .persistence.runtime import compose_repository
from .persistence.repository import (
    PostgreSQLInspectionRepository,
    RepositoryUnavailable,
)
from .services import InspectionService


def create_app(
    *,
    analyzer: PhotoAnalyzer | None = None,
    image_source: ImageStore | None = None
) -> FastAPI:
    analyzer_source = getattr(analyzer, "image_source", None)
    if (
        image_source is not None
        and analyzer_source is not None
        and image_source is not analyzer_source
    ):
        raise ValueError("Upload and analyzer must share the same image source")
    image_source = image_source if image_source is not None else analyzer_source

    cleanup = ExitStack()
    try:
        repository, owned_engine = compose_repository()
        if owned_engine is not None:
            cleanup.callback(owned_engine.dispose)
        bindings = repository if isinstance(repository, PostgreSQLInspectionRepository) else None
        if image_source is None:
            image_source, owned_store_client = compose_image_store(bindings)
            if owned_store_client is not None:
                cleanup.callback(owned_store_client.close)
        content = PhotoContent(image_source, bindings)
        verified_source = content if isinstance(repository, PostgreSQLInspectionRepository) else image_source
        if analyzer_source is not None and verified_source is not image_source:
            # Keep caller-owned adapters reusable; only the app-local copy uses
            # the verified reader. The provider/client remains caller-owned.
            if is_dataclass(analyzer):
                analyzer = replace(analyzer, image_source=verified_source)
            else:
                analyzer = copy(analyzer)
                analyzer.image_source = verified_source
        if analyzer is None:
            analyzer, owned_client = compose_analyzer(verified_source)
            if owned_client is not None:
                cleanup.callback(owned_client.close)

        @asynccontextmanager
        async def lifespan(app):
            try:
                yield
            finally:
                cleanup.close()

        app = FastAPI(
            title="RoomProof — inspection workflow",
            version="0.1.0",
            lifespan=lifespan,
            description=(
                "Inspection workflow with explicitly selected photo storage. "
                "Memory and fake analysis are defaults; PostgreSQL and real analysis require explicit configuration."
            ),
        )
        app.state.image_source = verified_source
        app.state.photo_content = content
        app.state.inspection_service = InspectionService(repository, analyzer)
        _configure_app(app)
        return app
    except BaseException:
        cleanup.close()
        raise


def _configure_app(app):
    async def not_found(request: Request, exc: NotFound):
        return JSONResponse(
            status_code=404,
            content={
                "error": {
                    "code": "not_found",
                    "message": "Resource not found in the requested inspection.",
                }
            },
        )

    async def conflict(request: Request, exc: TransitionConflict):
        return JSONResponse(
            status_code=409,
            content={
                "error": {
                    "code": "transition_conflict",
                    "message": "This operation conflicts with the current state.",
                }
            },
        )

    async def invalid(request: Request, exc: InvalidDomainData):
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "invalid_domain_input",
                    "message": "Input violates inspection or evidence rules.",
                }
            },
        )

    async def unavailable(request: Request, exc: RepositoryUnavailable):
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "code": "storage_unavailable",
                    "message": "Inspection storage is temporarily unavailable.",
                }
            },
            headers={"Cache-Control": "no-store"},
        )

    app.add_exception_handler(RepositoryUnavailable, unavailable)
    app.add_exception_handler(ImageStorageUnavailable, unavailable)
    app.add_exception_handler(NotFound, not_found)
    app.add_exception_handler(TransitionConflict, conflict)
    app.add_exception_handler(InvalidDomainData, invalid)
    app.include_router(router)
    app.include_router(content_router)
    app.include_router(report_router)
