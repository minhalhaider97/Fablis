import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import IntegrityError

from app.api.router import api_router
from app.api.routes.health import router as health_router
from app.core.settings import get_settings
from app.platform.persistence import storage
from app.platform.persistence.database import factory, query
from app.platform.shared.errors import http_error, validation_error


@asynccontextmanager
async def lifespan(application):
    async with factory()() as db:
        await query(db, "SELECT 1 FROM datalift.users LIMIT 1")
    await asyncio.to_thread(storage.initialize)
    yield


async def integrity_error(request, error):
    return await http_error(
        request,
        HTTPException(
            409,
            {
                "code": "conflict",
                "message": "This record conflicts with an existing record.",
            },
        ),
    )


def create_app():
    settings = get_settings()
    settings.validate_deployment()
    app = FastAPI(title=settings.app_name, version="0.2.0", lifespan=lifespan)

    @app.middleware("http")
    async def request_telemetry(request, call_next):
        # Log the route template, never query values, cookies, OAuth codes or image data.
        identifier = str(uuid4())
        request.state.request_id = identifier
        started, status = time.perf_counter(), 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["X-Request-ID"] = identifier
            return response
        finally:
            route = request.scope.get("route")
            logging.getLogger("uvicorn.error").info(
                json.dumps(
                    {
                        "event": "http_request",
                        "request_id": identifier,
                        "method": request.method,
                        "route": getattr(route, "path", "unmatched"),
                        "status": status,
                        "response_headers_ms": round((time.perf_counter() - started) * 1000),
                    }
                )
            )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.app_origins),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.add_exception_handler(HTTPException, http_error)
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_exception_handler(IntegrityError, integrity_error)
    app.include_router(health_router)
    app.include_router(api_router, prefix=settings.api_v1_prefix)
    return app


app = create_app()
