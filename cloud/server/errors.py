"""统一错误响应。

所有错误（业务错误、HTTP 404/405、请求体验证失败）都返回同一结构::

    {"error": {"code": "UNAUTHORIZED", "message": "...", "details": {...}}}
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ApiError(Exception):
    """带稳定错误码的业务异常。"""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


def error_payload(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    """构造统一错误响应体。"""
    return {"error": {"code": code, "message": message, "details": details or {}}}


#: 常见错误码的默认说明
DEFAULT_MESSAGES: dict[int, tuple[str, str]] = {
    401: ("UNAUTHORIZED", "未提供有效身份凭证"),
    403: ("FORBIDDEN", "没有权限执行该操作"),
    404: ("NOT_FOUND", "资源不存在"),
    409: ("CONFLICT", "资源状态冲突"),
    422: ("VALIDATION_ERROR", "请求参数不合法"),
}


def install_error_handlers(app: FastAPI) -> None:
    """在 FastAPI 应用上注册统一错误处理器。"""

    @app.exception_handler(ApiError)
    async def _handle_api_error(_: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(exc.code, exc.message, exc.details),
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content=error_payload(
                "VALIDATION_ERROR",
                "请求参数不合法",
                {"errors": _simplify_validation_errors(exc.errors())},
            ),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        code, message = DEFAULT_MESSAGES.get(exc.status_code, ("HTTP_ERROR", str(exc.detail)))
        return JSONResponse(
            status_code=exc.status_code,
            content=error_payload(code, message, {"detail": exc.detail}),
        )


def _simplify_validation_errors(errors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把 pydantic 的详细报错裁剪成前端可读的最小结构。"""
    simplified: list[dict[str, Any]] = []
    for item in errors:
        simplified.append(
            {
                "loc": [str(part) for part in item.get("loc", ())],
                "msg": item.get("msg", ""),
                "type": item.get("type", ""),
            }
        )
    return simplified
