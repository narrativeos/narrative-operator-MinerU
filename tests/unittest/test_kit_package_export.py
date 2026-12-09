"""验证 package 交接包形态（ADR-0046 §2）：只有 middle_json + 素材，自有渲染显式才出。

交接包与完整结果包的差异必须可机器核对——package 缺了素材是残缺交接，
zip 丢了 markdown 是既有能力回退，两侧都要钉住。
"""

from __future__ import annotations

import base64
import json
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from mineru.kit.common import OUTPUT_FILE_SUFFIXES, resolve_single_output_path, save_parse_result
from mineru.parser.base import ParseResult
from mineru.parser.writer import DataWriter
from mineru.types import ImageBlock, ImageBodyBlock, MiddleJson, PageInfo


@pytest.fixture
def image_bytes() -> bytes:
    """生成可逐字节核对的最小 PNG 素材。"""
    output = BytesIO()
    Image.new("RGB", (2, 2), "red").save(output, format="PNG")
    return output.getvalue()


@pytest.fixture
def parse_result(image_bytes: bytes) -> ParseResult:
    """构造包含内嵌图片的解析结果，与 zip 导出测试同源。"""
    return ParseResult(
        MiddleJson(
            pages=[
                PageInfo(
                    page_idx=0,
                    blocks=[
                        ImageBlock(
                            type="image",
                            index=0,
                            content=[
                                ImageBodyBlock(
                                    type="image_body",
                                    index=0,
                                    content="",
                                    image_base64="data:image/png;base64," + base64.b64encode(image_bytes).decode(),
                                )
                            ],
                        )
                    ],
                )
            ],
            is_full_document=True,
            metadata={"file_suffix": "docx", "producer": {"name": "mineru", "version": "test"}},
        )
    )


class _RecordingDataWriter(DataWriter):
    """把落盘动作记进内存字典，核对 save 写了哪些条目。"""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def write(self, path: str, data: bytes) -> None:
        self.files[path] = data

    def write_string(self, path: str, data: str) -> None:
        self.write(path, data.encode("utf-8"))


def test_save_extras_false_writes_only_handoff_package(parse_result: ParseResult, image_bytes: bytes) -> None:
    """extras=False 的 save 只写 middle_json 与素材，不渲染自有出口产物。"""
    writer = _RecordingDataWriter()
    parse_result.save(writer, extras=False)
    images = [name for name in writer.files if name.startswith("images/")]
    assert set(writer.files) == {"middle_json.json", *images}
    assert writer.files[images[0]] == image_bytes
    middle = json.loads(writer.files["middle_json.json"])
    assert middle["schema"] == "docvortex.middle"


def test_save_defaults_keep_existing_capabilities(parse_result: ParseResult) -> None:
    """既有消费方走默认参数：markdown 与 structured_content 照常落盘。"""
    writer = _RecordingDataWriter()
    parse_result.save(writer)
    text_files = {name for name in writer.files if not name.startswith("images/")}
    assert text_files == {"markdown.md", "middle_json.json", "structured_content.json"}
    assert any(name.startswith("images/") for name in writer.files)


def test_package_format_is_handoff_zip(tmp_path: Path, parse_result: ParseResult, image_bytes: bytes) -> None:
    """--format package 的 zip 里只有交接物：协议 + 素材，没有渲染产物。"""
    dest = tmp_path / "report.zip"
    save_parse_result(parse_result, dest, "package")
    with zipfile.ZipFile(dest) as archive:
        names = set(archive.namelist())
        images = [name for name in names if name.startswith("images/")]
        assert names == {"middle_json.json", *images}
        assert archive.read(images[0]) == image_bytes


def test_zip_format_still_carries_own_render(tmp_path: Path, parse_result: ParseResult) -> None:
    """显式 zip 仍是完整结果包——package 不吞掉既有能力。"""
    dest = tmp_path / "report.zip"
    save_parse_result(parse_result, dest, "zip")
    with zipfile.ZipFile(dest) as archive:
        names = set(archive.namelist())
    assert {"markdown.md", "middle_json.json", "structured_content.json"} <= names


def test_package_format_registered_in_cli_vocabulary(tmp_path: Path) -> None:
    """CLI 词表与输出命名规则接纳 package（与 zip 同为归档）。"""
    assert "package" in OUTPUT_FILE_SUFFIXES
    source = tmp_path / "paper.pdf"
    dest = resolve_single_output_path(source, tmp_path / "out", "package")
    assert dest.name == "paper.zip"
