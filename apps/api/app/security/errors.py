"""Exception handlers that keep error responses generic.

* 5xx never carries exception text or stack traces; the real error is logged
  server-side with an error_id that is also returned to the client.
* 422 is only returned to *authenticated* callers. FastAPI parses the JSON body
  before running dependencies, so a malformed body would otherwise yield a 422
  (revealing the request schema) before auth ran. Here we re-check auth first.
* 422 bodies omit field-level detail unless docs are enabled (local dev).
"""

from __future__ import annotations

import logging
import uuid

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.deps.deps import get_supabase_creds
from app.deps.supabase_client import (
    UNAUTHORIZED_DETAIL,
    parse_bearer,
    resolve_user_id_from_creds,
)

from .config import SecurityConfig

log = logging.getLogger(__name__)

GENERIC_500 = "Something went wrong. Please try again."


def _unauthorized_response() -> JSONResponse:
    return JSONResponse(
        status_code=401,
        content={"detail": UNAUTHORIZED_DETAIL},
        headers={"WWW-Authenticate": "Bearer"},
    )


async def _is_authenticated(request: Request) -> bool:
    if getattr(request.state, "user_id", None):
        return True  # auth dependency already ran and succeeded
    token = parse_bearer(request.headers.get("authorization"))
    if token is None:
        return False
    try:
        creds = get_supabase_creds(request)
    except Exception:
        return False
    return bool(await run_in_threadpool(resolve_user_id_from_creds, creds, token))


def install_error_handlers(app: FastAPI, config: SecurityConfig) -> None:
    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        if not await _is_authenticated(request):
            return _unauthorized_response()
        if config.enable_docs:
            errors = [
                {"loc": e.get("loc"), "msg": e.get("msg"), "type": e.get("type")}
                for e in exc.errors()
            ]
            return JSONResponse(status_code=422, content={"detail": errors})
        return JSONResponse(status_code=422, content={"detail": "Invalid request"})

    @app.exception_handler(StarletteHTTPException)
    async def http_handler(request: Request, exc: StarletteHTTPException):
        if exc.status_code >= 500:
            error_id = str(uuid.uuid4())
            log.error(
                "HTTP %s on %s %s (error_id=%s): %s",
                exc.status_code, request.method, request.url.path, error_id, exc.detail,
            )
            return JSONResponse(
                status_code=exc.status_code,
                content={"detail": GENERIC_500, "error_id": error_id},
            )
        return await http_exception_handler(request, exc)

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception):
        error_id = str(uuid.uuid4())
        log.exception(
            "Unhandled error on %s %s (error_id=%s)",
            request.method, request.url.path, error_id,
        )
        return JSONResponse(
            status_code=500,
            content={"detail": GENERIC_500, "error_id": error_id},
        )
