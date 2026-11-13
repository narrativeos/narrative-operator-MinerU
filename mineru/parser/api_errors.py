# Copyright (c) Opendatalab. All rights reserved.
"""fork 侧 API 错误信封。

从 ``api_server.py`` 抽出成叶子模块：``jobs_service`` 这类 fork 模块需要抛同样的错误，
但 ``api_server`` 会导入它们，错误定义留在 ``api_server`` 里就会形成环。行为与原实现一致。
"""

from __future__ import annotations

from typing import Any, NoReturn

from pydantic import BaseModel, ConfigDict
from starlette.responses import JSONResponse

from ..tasks.errors import ApiServerError as _TasksApiServerError

_PYDANTIC_CONFIG = ConfigDict(extra="forbid")


class JobsErrorDetail(BaseModel):
    """jobs 面的错误体：比上游 Tasks 多一个必填的 ``type``（ADR-0041 P0 快照钉着）。

    类名带 ``Jobs`` 前缀是有意的：OpenAPI 的组件名取 ``__name__``，两个同名模型同时出现在
    一个应用里时 FastAPI 会把**两个都**改成模块限定名，于是上游那个 ``ErrorDetail`` 从公共
    契约里消失。名字要让给上游模型，fork 的形状用自己的名字记录。
    """

    model_config = _PYDANTIC_CONFIG
    type: str
    code: str | None = None
    message: str
    param: str | None = None


class JobsErrorResponse(BaseModel):
    model_config = _PYDANTIC_CONFIG
    error: JobsErrorDetail


# 错误类只有一个：jobs 面与 Tasks 面共用 `mineru.tasks.errors.ApiServerError`。
# 这里曾另立一份同名类，只为携带 jobs 契约的 `type`。但异常按**类**匹配，两份同名类等于把
# `except ApiServerError` 劈成两半：FileStore 抛 parser 那份，Tasks 面与上游派生测试捕获 tasks
# 那份，于是漏掉的直接落进通用 500。`type` 的差异归**出口**（`_error_response_for_path` 按
# surface 选形态），不归异常类——与 `JobsErrorDetail` 同一套让名规则。
ApiServerError = _TasksApiServerError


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
        JobsErrorDetail(
            type=error_type,
            code=code,
            message=message,
            param=param,
        ),
    )


# 上游 Tasks 面的错误体是 {code, message, param}，jobs 面另有 type（契约快照钉着）。
# 差异放在**出口**按路径选形态，而不是再造第二个错误类——错误类必须只有一个，
# 否则 exception_handler 的匹配会漏掉一半，错误直接变成 500。
# 反过来判定：**只有 jobs 轮询/创建面**保留带 `type` 的旧形状，其余一律上游形。
# 原先按 Tasks 前缀白名单判，漏掉了 Router 真正会去探的 /v1/usage——worker 的 401 带上 `type`
# 之后，Router 的转发口用上游 Tasks 的 strict 错误模型校验（`extra="forbid"`，无 type）直接
# 校验失败，把 401 报成 502。白名单永远会漏一两个端点；jobs 面是有限且明确的。
# `/v1/usage` **不在**这里：它同时是 jobs 面的读数口和 Router 的能力预检端点。Router 的转发口
# 用上游 Tasks 的 strict 错误模型校验它，多一个 `type` 就整条判成无效上游响应，于是 worker 的
# 401 变成 Router 的 502。两边都要的形状只能取上游那个。
# `/v1/files*` 同样**不在**这里：上游测试要求它的 404 是 {code, message}，而 ADR-0041 P0 的
# 快照只在 `/v1/parse/jobs*` 上钉住带 type 的信封（test_api_jobs_contract_snapshot 的
# ERROR_ENVELOPE_KEYS 只出现在那两个端点的断言里）。没有契约钉着的地方取上游形状。
JOBS_SURFACE_PREFIXES: tuple[str, ...] = ("/v1/parse",)


def _error_response_for_path(path: str, status_code: int, error: JobsErrorDetail) -> JSONResponse:
    """按 surface 选错误体形态：Tasks 面与上游同形（无 type），其余保持 jobs 契约。"""
    if not path.startswith(JOBS_SURFACE_PREFIXES):
        detail: dict[str, Any] = {"code": error.code, "message": error.message}
        # 上游 Tasks 的 param 是可选字段，缺省时**整个键都不出现**；发 `"param": null`
        # 是 fork 自己的形状。上游测试按「param 不在体里」断言，这里跟着上游走。
        if error.param is not None:
            detail["param"] = error.param
        return JSONResponse(status_code=status_code, content={"error": detail})
    return _error_response(status_code, error)


def _error_response(status_code: int, error: JobsErrorDetail) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content=JobsErrorResponse(error=error).model_dump(by_alias=True),
    )


__all__ = [
    "ApiServerError",
    "JobsErrorDetail",
    "JobsErrorResponse",
    "_PYDANTIC_CONFIG",
    "_error_response",
    "_error_response_for_path",
    "JOBS_SURFACE_PREFIXES",
    "_raise_api_error",
]
