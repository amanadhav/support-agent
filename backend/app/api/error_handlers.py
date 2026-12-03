"""Map every error raised outside an event stream to the contract's error shape."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.errors import ApiError, ErrorDetail, ErrorResponse, InvalidRequest

_MAX_REPORTED_PROBLEMS = 5
# Errors the framework raises itself: unknown route, wrong method, oversized body.
_HTTP_CODES = {404: "NOT_FOUND", 405: "METHOD_NOT_ALLOWED", 413: "PAYLOAD_TOO_LARGE"}


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _handle_api_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(StarletteHTTPException, _handle_http_error)


def error_response(error: ApiError) -> JSONResponse:
    return JSONResponse(status_code=error.status_code, content=error.to_response().model_dump())


async def _handle_api_error(request: Request, error: ApiError) -> JSONResponse:
    return error_response(error)


async def _handle_validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    return error_response(InvalidRequest(_describe(error)))


async def _handle_http_error(request: Request, error: StarletteHTTPException) -> JSONResponse:
    fallback = "INVALID_REQUEST" if error.status_code < 500 else "INTERNAL"
    detail = ErrorDetail(
        code=_HTTP_CODES.get(error.status_code, fallback), message=str(error.detail)
    )
    return JSONResponse(
        status_code=error.status_code,
        content=ErrorResponse(error=detail).model_dump(),
        headers=error.headers,
    )


def _describe(error: RequestValidationError) -> str:
    """Name the offending fields. The rejected values are left out: they may be personal."""
    problems = [
        f"{'.'.join(str(part) for part in problem['loc'])}: {problem['msg']}"
        for problem in error.errors()[:_MAX_REPORTED_PROBLEMS]
    ]
    return "; ".join(problems) or InvalidRequest.default_message
