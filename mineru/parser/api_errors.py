# Copyright (c) Opendatalab. All rights reserved.
"""fork 侧 API 错误信封。

从 ``api_server.py`` 抽出成叶子模块：``jobs_service`` 这类 fork 模块需要抛同样的错误，
但 ``api_server`` 会导入它们，错误定义留在 ``api_server`` 里就会形成环。行为与原实现一致。
"""

from __future__ import annotations

from typing import NoReturn

from pydantic import BaseModel, ConfigDict
from starlette.responses import JSONResponse

_PYDANTIC_CONFIG = ConfigDict(extra="forbid")


class ErrorDetail(BaseModel):
    model_config = _PYDANTIC_CONFIG
    type: str
    code: str | None = None
    message: str
    param: str | None = None


class ErrorResponse(BaseModel):
    model_config = _PYDANTIC_CONFIG
    error: ErrorDetail


class ApiServerError(Exception):
    """Structured API error raised by parser API business logic."""

    def __init__(self, status_code: int, error: ErrorDetail) -> None:
        super().__init__(error.message)
        self.status_code = status_code
        self.error = error


def _raise_api_error(
    status_code: int,
    *,
    error_type: str,
    code: str | None,
    message: str,
    param: str | None = None,
) -> NoReturn:
    raise ApiServerError(
        status_code,
        ErrorDetail(
            type=error_type,
            code=code,
            message=message,
            param=param,
        ),
    )


def _error_response(status_code: int, error: ErrorDetail) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=ErrorResponse(error=error).model_dump(by_alias=True),
    )


__all__ = [
    "ApiServerError",
    "ErrorDetail",
    "ErrorResponse",
    "_PYDANTIC_CONFIG",
    "_error_response",
    "_raise_api_error",
]
