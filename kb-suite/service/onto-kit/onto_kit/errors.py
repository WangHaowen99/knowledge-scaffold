"""The error shape every ontology service returns: ``{"error": {"code", "message", ...}}``."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

# code -> default HTTP status (contracts ontology-package/v1 §2 and friends)
STATUS = {
    "bad_request": 400,
    "auth_required": 401,
    "forbidden": 403,
    "not_found": 404,
    "conflict": 409,
    "revision_mismatch": 409,
    "payload_too_large": 413,
    "unsupported": 501,
    "unavailable": 503,
    "internal": 500,
}

# at most this many extra scalar fields are passed through on an error object
_MAX_EXTRA = 10


class ApiError(Exception):
    def __init__(self, code: str, message: str, status: int | None = None, **extra: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status or STATUS.get(code, 400)
        self.extra = {k: v for k, v in list(extra.items())[:_MAX_EXTRA]}

    def body(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "message": self.message, **self.extra}}


def not_found(what: str) -> ApiError:
    return ApiError("not_found", f"{what} 不存在")


def forbidden(message: str = "没有权限") -> ApiError:
    return ApiError("forbidden", message)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(exc.body(), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(p) for p in first.get("loc", ()) if p != "body")
        message = f"参数不合法：{where} {first.get('msg', '')}".strip()
        return JSONResponse(ApiError("bad_request", message).body(), status_code=400)
