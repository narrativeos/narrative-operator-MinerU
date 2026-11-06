# Copyright (c) Opendatalab. All rights reserved.
"""jobs 面的产物引用模型（fork 扩展）。

放在独立模块是为了让产物写入逻辑不必反向依赖 ``api_server``：``api_server`` 单向导入这里，
换 Tasks 内核（ADR-0041 P1）时产物形状仍有一处定义。
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

_PYDANTIC_CONFIG = ConfigDict(extra="forbid")


class OutputFileRef(BaseModel):
    model_config = _PYDANTIC_CONFIG
    file_id: str
    bytes: int


class OutputFiles(BaseModel):
    """Per-file output artifacts. Content is downloaded via the Files API."""

    model_config = _PYDANTIC_CONFIG
    markdown: OutputFileRef | None = None
    markdown_source: OutputFileRef | None = None
    middle_json: OutputFileRef | None = None
    structured_content: OutputFileRef | None = None
    layout_quality: OutputFileRef | None = None
    layout_pdf: OutputFileRef | None = None
    layout_pdf_translated: OutputFileRef | None = None
    html: OutputFileRef | None = None
    latex: OutputFileRef | None = None
    docx: OutputFileRef | None = None
    zip: OutputFileRef | None = None


__all__ = ["OutputFileRef", "OutputFiles"]
