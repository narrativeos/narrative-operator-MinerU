# Copyright (c) Opendatalab. All rights reserved.
"""jobs 面的产物引用模型。

定义已搬到 ``mineru.tasks.contracts``（ADR-0041 P1）：Tasks 执行记录也要携带产物集合，
而 contract 层不该反向依赖 parser。这里保持再导出，parser 侧的既有 import 不变。
"""

from __future__ import annotations

from ..tasks.contracts import OutputFileRef, OutputFiles

__all__ = ["OutputFileRef", "OutputFiles"]
