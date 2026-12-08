"""ocr_mode 的跨通道一致性门禁。

同一个概念在 SDK 函数、SDK 类、CLI、Tasks 请求体、jobs 请求体、router 转发和 gradio 里都必须叫
同一个名字、取同一组值、默认同一个值。历史上这里出过两类事故：类构造参数叫 parse_mode，以及
文档声称某个 HTTP 面没有这个字段（其实有，只是查的人用了另一个名字）。所以用签名与模型字段来判，
不靠文档措辞。
"""

from __future__ import annotations

import inspect
import pathlib
from typing import get_args, get_origin, get_type_hints

import pytest

import mineru
from mineru.doclib.services import parse_execution_svc
from mineru.doclib.types import ParseRequest
from mineru.kit.commands.parse import parse_cmd
from mineru.kit.gradio import conversion_service
from mineru.kit.router import tasks as router_tasks
from mineru.parser import MinerUApiParser, MinerUParser, parse, parse_async
from mineru.parser.api_server import CreateJobRequest
from mineru.parser.jobs_bridge import options_from_job_request
from mineru.tasks.contracts import CreateTaskRequest
from mineru.types import OCR_MODES, validate_ocr_mode

OCR_MODES = ("auto", "txt", "ocr")


def _literal_values(annotation: object) -> tuple[str, ...]:
    """把 Literal[...]（含 Optional 包装）展平成取值元组。"""
    if get_origin(annotation) is None:
        return (str(annotation),)
    values: list[str] = []
    for arg in get_args(annotation):
        if arg is type(None):
            continue
        nested = _literal_values(arg)
        values.extend(nested if get_origin(arg) is not None else (arg,))
    return tuple(str(value) for value in values)


def _annotation_of(func: object, name: str) -> object:
    """签名里的注解可能是字符串（PEP 563），用 get_type_hints 解析成真正的类型。"""
    hints = get_type_hints(func)  # type: ignore[type-var]
    return hints[name]


class TestSignatures:
    @pytest.mark.parametrize("func", [parse, parse_async, MinerUParser.__init__, MinerUApiParser.__init__])
    def test_channel_accepts_ocr_mode(self, func: object) -> None:
        assert OCR_MODES == _literal_values(_annotation_of(func, "ocr_mode"))

    def test_cli_exposes_the_same_vocabulary(self) -> None:
        """typer 对 Literal 支持不稳，CLI 参数仍是 str；因此这里校验的是词表、默认值与入口校验。"""
        parameter = inspect.signature(parse_cmd).parameters["ocr_mode"]
        assert parameter.default.default == "auto"
        source = inspect.getsource(parse_cmd)
        assert '"--ocr-mode"' in source
        assert all(mode in parameter.default.help for mode in OCR_MODES)
        assert "validate_ocr_mode" in source
        assert "ocr_mode=parse_ocr_mode" in source

    def test_sdk_channels_default_to_auto(self) -> None:
        for func in (parse, parse_async, MinerUParser.__init__):
            assert inspect.signature(func).parameters["ocr_mode"].default == "auto"

    def test_api_parser_keeps_unset_as_none(self) -> None:
        """HTTP 客户端侧默认 None：未显式指定就不要往请求体里塞字段。"""
        assert inspect.signature(MinerUApiParser.__init__).parameters["ocr_mode"].default is None



class TestRequestModels:
    def test_tasks_and_jobs_agree(self) -> None:
        for model in (CreateTaskRequest, CreateJobRequest):
            field = model.model_fields["ocr_mode"]
            assert _literal_values(field.annotation)[:3] == OCR_MODES
            assert field.default == "auto", model

    def test_jobs_bridge_forwards_mode(self) -> None:
        body = CreateJobRequest.model_validate(
            {"files": [{"source": {"type": "inline", "name": "a.pdf", "data": "AA=="}}], "ocr_mode": "ocr"}
        )
        options = options_from_job_request(body, tier="flash")
        assert options.ocr_mode == "ocr"

    def test_router_forwards_mode_to_worker(self) -> None:
        assert '"ocr_mode": options.ocr_mode' in inspect.getsource(router_tasks)

    def test_gradio_checkbox_maps_to_mode(self) -> None:
        source = inspect.getsource(conversion_service)
        assert 'ocr_mode="ocr"' in source and "force_ocr" in source


class TestParserClassNaming:
    def test_ocr_mode_is_canonical(self) -> None:
        assert MinerUParser(tier="flash", ocr_mode="ocr").ocr_mode == "ocr"

    def test_legacy_alias_still_works_and_agrees(self) -> None:
        parser = MinerUParser(tier="flash", parse_mode="ocr")
        assert parser.ocr_mode == "ocr"
        assert parser.parse_mode == "ocr"

    def test_conflicting_names_are_rejected(self) -> None:
        with pytest.raises(ValueError, match="不一致"):
            MinerUParser(tier="flash", ocr_mode="txt", parse_mode="ocr")


class TestSingleVocabulary:
    """词表只有一处定义，通道不得各写一遍字面量。"""

    _ALLOWED_INLINE = frozenset({"mineru/types.py", "mineru/backend/analysis/contracts.py"})

    def test_channel_modules_use_the_shared_alias(self) -> None:
        root = pathlib.Path(mineru.__file__).parent
        offenders: list[str] = []
        for path in sorted(root.rglob("*.py")):
            relative = str(path.relative_to(root.parent))
            if relative in self._ALLOWED_INLINE:
                continue
            if '"auto", "txt", "ocr"' in path.read_text(encoding="utf-8"):
                offenders.append(relative)
        assert offenders == []

    def test_internal_alias_matches_the_public_one(self) -> None:
        """backend 内部沿用上游的 ParseMode 名字，但取值必须与公开词表一致。"""
        from mineru.backend.analysis.contracts import ParseMode

        assert _literal_values(ParseMode) == OCR_MODES

    def test_validator_rejects_unknown_modes(self) -> None:
        for bad in ("OCRing", "", "force", None):
            with pytest.raises(ValueError, match="Unsupported OCR mode"):
                validate_ocr_mode(bad)  # type: ignore[arg-type]
        assert validate_ocr_mode("OCR") == "ocr"
        assert validate_ocr_mode(None, allow_none=True) is None


class TestDoclibContractIsClosed:
    """doclib 不暴露引擎执行选项，这是 ADR-0043 的决定，不是漏接。"""

    def test_parse_request_fields_are_pinned(self) -> None:
        """字段集合钉死。加任何引擎旋钮都要同时改解析身份 `(sha256, tier, page_range)` 与那份 ADR。

        `coordinate_page_count`（上游 4.4.0 长页分页）不新增身份维度：它是选页时的坐标
        声明，经分页计划翻译成具体 `page_range` 后仍按 `(sha256, tier, 翻译后 page_range)`
        入身份；声明与当前分页不匹配时直接 `stale_cache`，不产生第二份产物。
        """
        assert set(ParseRequest.model_fields) == {
            "path",
            "tier",
            "page_range",
            "coordinate_page_count",
            "force",
            "remote",
        }

    def test_doclib_execution_does_not_set_a_mode(self) -> None:
        """doclib 走 MinerUApiParser 时只传 tier，其余按服务端默认（也就是 `auto`）执行。"""
        source = inspect.getsource(parse_execution_svc)
        assert "ocr_mode=" not in source
        assert "tier=resolved_tier" in source


if __name__ == "__main__":
    pytest.main([__file__, "-q"])
