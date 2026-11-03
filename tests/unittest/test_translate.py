"""MiddleJson 翻译管线测试：抽取、引擎、缓存、写回与编排。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from _span_test_utils import inline_text
from docvortex.schema import Producer

from mineru.integrations.docvortex import build_metadata
from mineru.translate import (
    TranslationCache,
    TranslateConfig,
    extract_units,
    make_cache_key,
    restore_units,
    translate_middle_json,
)
from mineru.translate.engine import OpenAICompatibleEngine, build_system_prompt
from mineru.types import (
    AlgorithmBodyBlock,
    BlockType,
    ChartAnnotationBlock,
    ChartBlock,
    ChartBodyBlock,
    CodeAnnotationBlock,
    CodeBodyBlock,
    CodeBlock,
    CodeInlineSpan,
    EquationBlock,
    EquationInlineSpan,
    HyperlinkSpan,
    ListBlock,
    MiddleJson,
    PageAuxTextBlock,
    PageInfo,
    TableAnnotationBlock,
    TableBlock,
    TableBodyBlock,
    TextBlock,
    TextSpan,
)


def _middle(*pages: PageInfo) -> MiddleJson:
    """构造无需 PDF bbox 的最小严格 MiddleJson。"""
    return MiddleJson(
        pages=list(pages),
        is_full_document=True,
        metadata={"file_suffix": "docx", "producer": Producer(name="mineru", version="test")},
        extensions=build_metadata(effort="flash", parse_mode="txt"),
    )


def _page(page_idx: int, *blocks: Any) -> PageInfo:
    """顶层 block 按位置自动编号；视觉父块的 body 子块 index 与父块保持一致。"""
    indexed = []
    for i, block in enumerate(blocks):
        block = block.model_copy(update={"index": i})
        children = getattr(block, "content", None)
        if isinstance(children, list) and children and hasattr(children[0], "index"):
            children = [child.model_copy(update={"index": i}) for child in children]
            block = block.model_copy(update={"content": children})
        indexed.append(block)
    return PageInfo(page_idx=page_idx, blocks=indexed)


def _text_block(*spans: Any, **kwargs: Any) -> TextBlock:
    return TextBlock(type=BlockType.TEXT, content=list(spans), **kwargs)


def _mixed_block() -> TextBlock:
    """文字 + 行内公式 + 行内代码 + 超链接的混合 block。"""
    return _text_block(
        TextSpan(type="text", content="Hello "),
        EquationInlineSpan(type="equation_inline", content="E=mc^2"),
        TextSpan(type="text", content=" world"),
        CodeInlineSpan(type="code_inline", content="x=1"),
        HyperlinkSpan(type="hyperlink", url="https://example.com", content=[TextSpan(type="text", content="link")]),
    )


class FakeEngine:
    """按映射表返回译文的假引擎；fail 集合内的文本抛出异常。"""

    def __init__(self, mapping: dict[str, str], fail: set[str] | None = None) -> None:
        self.mapping = mapping
        self.fail = fail or set()
        self.calls: list[str] = []
        self.closed = False

    async def translate(self, text: str) -> str:
        self.calls.append(text)
        if text in self.fail:
            raise RuntimeError("boom")
        if text not in self.mapping:
            raise AssertionError(f"unexpected text: {text!r}")
        return self.mapping[text]

    async def close(self) -> None:
        self.closed = True


def _config(**kwargs: Any) -> TranslateConfig:
    return TranslateConfig(api_key="test-key", model="test-model", **kwargs)


# ---------------------------------------------------------------- 抽取


def test_extract_flattens_spans_with_placeholders() -> None:
    """混合 block 拍平为带占位符文本，占位符按出现顺序编号。"""
    middle = _middle(_page(0, _mixed_block()))
    units = extract_units(middle)
    assert len(units) == 1
    unit = units[0]
    assert unit.text == "Hello {v0} world{c0}{l0}link{l1}"
    assert unit.placeholders == ("v0", "c0", "l0", "l1")
    assert unit.block_type == "text"
    assert unit.block_path == (0,)
    assert unit.unit_id == "0:0"


def test_extract_skips_non_translatable_blocks() -> None:
    """页眉页脚页码、代码与公式 block 不参与翻译；纯公式文字块跳过。"""
    middle = _middle(
        _page(
            0,
            PageAuxTextBlock(type=BlockType.HEADER, content=[TextSpan(type="text", content="header")]),
            PageAuxTextBlock(type=BlockType.FOOTER, content=[TextSpan(type="text", content="footer")]),
            PageAuxTextBlock(type=BlockType.PAGE_NUMBER, content=[TextSpan(type="text", content="1")]),
            CodeBlock(
                type=BlockType.CODE,
                sub_type=BlockType.CODE,
                guess_lang="python",
                content=[
                    CodeBodyBlock(type=BlockType.CODE_BODY, content="print(1)"),
                    CodeAnnotationBlock(type=BlockType.CODE_CAPTION, content=[TextSpan(type="text", content="cap")]),
                ],
            ),
            EquationBlock(type=BlockType.EQUATION, content="x^2", image_base64="data:image/png;base64,"),
            _text_block(EquationInlineSpan(type="equation_inline", content="a")),
            _text_block(TextSpan(type="text", content="   ")),
            _text_block(TextSpan(type="text", content="正文")),
        )
    )
    units = extract_units(middle)
    assert [unit.block_path for unit in units] == [(3, 1), (7,)]
    assert [unit.block_type for unit in units] == ["code_caption", "text"]
    assert units[1].text == "正文"


def test_extract_recurses_into_lists() -> None:
    """列表子块按嵌套路径抽取，unit_id 确定性。"""
    middle = _middle(
        _page(
            0,
            ListBlock(
                type=BlockType.LIST,
                content=[
                    TextBlock(type=BlockType.TEXT, content=[TextSpan(type="text", content="first")]),
                    ListBlock(
                        type=BlockType.LIST,
                        content=[TextBlock(type=BlockType.TEXT, content=[TextSpan(type="text", content="nested")])],
                    ),
                ],
            ),
        )
    )
    units = extract_units(middle)
    assert [unit.unit_id for unit in units] == ["0:0/0", "0:0/1/0"]
    assert [unit.text for unit in units] == ["first", "nested"]


# ---------------------------------------------------------------- 写回


def test_restore_round_trip_preserves_equations_and_links() -> None:
    """译文写回后公式/代码/链接结构保持，原文档不被修改。"""
    middle = _middle(_page(0, _mixed_block()))
    units = extract_units(middle)
    translated = "你好{v0} 世界{c0}{l0}链接{l1}"
    snapshot = middle.to_json()
    result, fallbacks = restore_units(middle, units, {units[0].unit_id: translated})
    assert fallbacks == 0
    assert middle.to_json() == snapshot

    spans = result.pages[0].blocks[0].content
    # inline_text 含公式/代码内容，用于校验各段顺序。
    assert inline_text(spans) == "你好E=mc^2 世界x=1链接"
    assert [span.type for span in spans] == ["text", "equation_inline", "text", "code_inline", "hyperlink"]
    assert spans[1].content == "E=mc^2"
    assert spans[3].content == "x=1"
    link = spans[4]
    assert isinstance(link, HyperlinkSpan)
    assert link.url == "https://example.com"
    assert inline_text(link.content) == "链接"
    # 结果仍是严格协议，可完整往返序列化。
    assert MiddleJson.from_json(result.to_json()).to_json() == result.to_json()


def test_restore_falls_back_on_placeholder_mismatch() -> None:
    """占位符缺失或乱序时整块回退原文并计数。"""
    middle = _middle(_page(0, _mixed_block()))
    units = extract_units(middle)
    snapshot = middle.to_json()
    missing = restore_units(middle, units, {units[0].unit_id: "你好 世界"})
    reordered = restore_units(middle, units, {units[0].unit_id: "你好{c0}{v0} 世界{l0}链接{l1}"})
    assert missing[1] == 1
    assert reordered[1] == 1
    assert missing[0].to_json() == reordered[0].to_json() == snapshot


def test_restore_preserves_common_style() -> None:
    """全部文字 Span 样式一致时译文保留该样式。"""
    bold = ["bold"]
    middle = _middle(
        _page(
            0,
            _text_block(
                TextSpan(type="text", content="Bold ", styles=bold),
                EquationInlineSpan(type="equation_inline", content="a"),
                TextSpan(type="text", content=" tail", styles=bold),
            ),
        )
    )
    units = extract_units(middle)
    result, fallbacks = restore_units(middle, units, {units[0].unit_id: "粗体{v0} 尾"})
    assert fallbacks == 0
    spans = result.pages[0].blocks[0].content
    assert spans[0].styles == bold
    assert spans[2].styles == bold


# ---------------------------------------------------------------- HTML 正文与算法


def _table_block() -> TableBlock:
    """含公式/代码/链接单元格与纯图片单元格的表格 block。"""
    return TableBlock(
        type=BlockType.TABLE,
        content=[
            TableBodyBlock(
                type=BlockType.TABLE_BODY,
                content=(
                    "<table><tr>"
                    "<td><b>Name</b> and <eq>x^2</eq></td>"
                    "<td>Value <code>a+b</code></td>"
                    '<td><a href="https://example.com">link</a></td>'
                    '<td><img src="c.png"></td>'
                    "</tr></table>"
                ),
            ),
            TableAnnotationBlock(type=BlockType.TABLE_CAPTION, content=[TextSpan(type="text", content="cap")]),
        ],
    )


def test_extract_html_table_cells() -> None:
    """表格按单元格拍平：公式/代码/链接占位符，样式展平，纯图片单元格跳过。"""
    middle = _middle(_page(0, _table_block()))
    units = extract_units(middle)
    cell_units = [u for u in units if u.cell_index >= 0]
    caption_units = [u for u in units if u.block_type == "table_caption"]
    # 3 个含文字单元格 + 1 个表注；纯图片单元格被跳过。
    assert len(cell_units) == 3
    assert len(caption_units) == 1
    assert cell_units[0].text == "Name and {v0}"
    assert cell_units[0].placeholders == ("v0",)
    assert cell_units[0].cell_index == 0
    assert cell_units[0].unit_id == "0:0/0:c0"
    assert cell_units[1].text == "Value {c0}"
    assert cell_units[1].placeholders == ("c0",)
    assert cell_units[2].text == "{l0}link{l1}"
    assert cell_units[2].placeholders == ("l0", "l1")


def test_restore_html_table_cells() -> None:
    """译文写回后表格结构/公式/代码/链接保持，原文档不被修改。"""
    middle = _middle(_page(0, _table_block()))
    units = extract_units(middle)
    cell_units = [u for u in units if u.cell_index >= 0]
    translations = {
        cell_units[0].unit_id: "名称 和 {v0}",
        cell_units[1].unit_id: "数值 {c0}",
        cell_units[2].unit_id: "{l0}链接{l1}",
    }
    snapshot = middle.to_json()
    result, fallbacks = restore_units(middle, units, translations)
    assert fallbacks == 0
    assert middle.to_json() == snapshot

    body = result.pages[0].blocks[0].content[0]
    assert isinstance(body, TableBodyBlock)
    html_content = body.content
    # 受保护元素结构保留
    assert "<eq>x^2</eq>" in html_content
    assert "<code>a+b</code>" in html_content
    assert 'href="https://example.com"' in html_content
    # 译文写入
    assert "名称" in html_content
    assert "数值" in html_content
    assert "链接" in html_content
    # 仍是严格协议，可完整往返序列化。
    assert MiddleJson.from_json(result.to_json()).to_json() == result.to_json()


def test_restore_html_falls_back_on_mismatch() -> None:
    """单元格占位符缺失时该单元格整体回退原文。"""
    middle = _middle(_page(0, _table_block()))
    units = extract_units(middle)
    cell_units = [u for u in units if u.cell_index >= 0]
    snapshot = middle.to_json()
    result, fallbacks = restore_units(middle, units, {cell_units[0].unit_id: "名称 和"})
    assert fallbacks == 1
    assert result.to_json() == snapshot


def test_extract_and_restore_chart_body_without_cells() -> None:
    """无表格结构的图表正文整体作为一个单元翻译。"""
    middle = _middle(
        _page(
            0,
            ChartBlock(
                type=BlockType.CHART,
                sub_type="bar",
                content=[
                    ChartBodyBlock(type=BlockType.CHART_BODY, content="<div>Chart title</div>"),
                    ChartAnnotationBlock(type=BlockType.CHART_CAPTION, content=[TextSpan(type="text", content="cap")]),
                ],
            ),
        )
    )
    units = extract_units(middle)
    body_units = [u for u in units if u.block_type == "chart_body"]
    assert len(body_units) == 1
    assert body_units[0].text == "Chart title"
    assert body_units[0].cell_index == 0
    result, fallbacks = restore_units(middle, units, {body_units[0].unit_id: "图表标题"})
    assert fallbacks == 0
    body = result.pages[0].blocks[0].content[0]
    assert isinstance(body, ChartBodyBlock)
    assert "图表标题" in body.content


def test_algorithm_body_translated() -> None:
    """算法正文（span 列表）参与翻译，行内公式保留。"""
    middle = _middle(
        _page(
            0,
            CodeBlock(
                type=BlockType.CODE,
                sub_type="algorithm",
                content=[
                    AlgorithmBodyBlock(
                        type=BlockType.ALGORITHM_BODY,
                        content=[
                            TextSpan(type="text", content="for "),
                            EquationInlineSpan(type="equation_inline", content="n"),
                            TextSpan(type="text", content=" in range"),
                        ],
                    ),
                ],
            ),
        )
    )
    units = extract_units(middle)
    assert len(units) == 1
    assert units[0].block_type == "algorithm_body"
    assert units[0].text == "for {v0} in range"
    result, fallbacks = restore_units(middle, units, {units[0].unit_id: "对于{v0}在区间"})
    assert fallbacks == 0
    body = result.pages[0].blocks[0].content[0]
    assert isinstance(body, AlgorithmBodyBlock)
    assert inline_text(body.content) == "对于n在区间"


# ---------------------------------------------------------------- 缓存


def test_cache_round_trip_and_key_sensitivity(tmp_path: Any) -> None:
    """缓存命中、跨实例持久化，且键随模型/语言变化。"""
    path = tmp_path / "cache.sqlite"
    cache = TranslationCache(path)
    key = make_cache_key(lang_in="auto", lang_out="zh", model="m1", prompt_version="v1", text="hello")
    assert cache.get(key) is None
    cache.set(key, "hello", "你好")
    assert cache.get(key) == "你好"

    reopened = TranslationCache(path)
    assert reopened.get(key) == "你好"
    other_model = make_cache_key(lang_in="auto", lang_out="zh", model="m2", prompt_version="v1", text="hello")
    other_lang = make_cache_key(lang_in="auto", lang_out="en", model="m1", prompt_version="v1", text="hello")
    assert reopened.get(other_model) is None
    assert reopened.get(other_lang) is None


# ---------------------------------------------------------------- 引擎


def _completion(content: str) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=f" {content} "))])


def test_build_system_prompt_source_language() -> None:
    """auto 源语言与显式源语言生成不同提示词。"""
    auto = build_system_prompt(_config(lang_in="auto", lang_out="zh"))
    explicit = build_system_prompt(_config(lang_in="en", lang_out="zh"))
    assert "the source language" in auto
    assert "from en to zh" in explicit
    assert "{v0}" in auto and "{l0}" in auto


def _fake_client(create: Any) -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def test_engine_retries_then_succeeds() -> None:
    """前两次失败后第三次成功，返回译文。"""
    attempts: list[int] = []

    async def create(**kwargs: Any) -> Any:
        attempts.append(len(attempts))
        if len(attempts) < 3:
            raise RuntimeError("transient")
        return _completion("ok")

    engine = OpenAICompatibleEngine(_config(), client=_fake_client(create))
    result = asyncio.run(engine.translate("hello"))
    assert result == "ok"
    assert len(attempts) == 3


def test_engine_limits_concurrency() -> None:
    """并发数不超过 max_concurrency。"""
    state = {"active": 0, "max": 0}

    async def create(**kwargs: Any) -> Any:
        state["active"] += 1
        state["max"] = max(state["max"], state["active"])
        await asyncio.sleep(0.01)
        state["active"] -= 1
        return _completion("ok")

    engine = OpenAICompatibleEngine(_config(max_concurrency=2), client=_fake_client(create))

    async def run() -> None:
        await asyncio.gather(*(engine.translate(f"t{i}") for i in range(8)))

    asyncio.run(run())
    assert state["max"] <= 2


def test_engine_real_http_round_trip() -> None:
    """真实 AsyncOpenAI 客户端经本地 HTTP 服务器完成一次翻译往返。"""
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    received: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 — http.server 约定
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            received.append(body)
            user_text = body["messages"][-1]["content"]
            translated = user_text.replace("Hello", "你好")
            payload = json.dumps({"choices": [{"message": {"role": "assistant", "content": translated}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        engine = OpenAICompatibleEngine(_config(base_url=f"http://127.0.0.1:{port}/v1"))
        result = asyncio.run(engine.translate("Hello world"))
        assert result == "你好 world"
        assert len(received) == 1
        assert received[0]["model"] == "test-model"
        assert received[0]["messages"][0]["role"] == "system"
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------- 管线


def test_pipeline_end_to_end_with_fake_engine() -> None:
    """端到端：抽取→翻译→写回，统计正确，原文档不变。"""
    middle = _middle(
        _page(0, _text_block(TextSpan(type="text", content="Hello world"))),
        _page(1, _mixed_block()),
    )
    units = extract_units(middle)
    mapping = {unit.text: f"译文-{i}" for i, unit in enumerate(units)}
    mapping[units[1].text] = "你好{v0} 世界{c0}{l0}链接{l1}"
    engine = FakeEngine(mapping)
    snapshot = middle.to_json()

    result = translate_middle_json(middle, _config(), engine=engine)

    assert middle.to_json() == snapshot
    assert result.stats.total_units == 2
    assert result.stats.translated == 2
    assert result.stats.failed == 0
    assert result.stats.fallbacks == 0
    # 外部传入的引擎由调用方持有，管线不负责关闭。
    assert inline_text(result.middle_json.pages[0].blocks[0].content) == "译文-0"
    assert inline_text(result.middle_json.pages[1].blocks[0].content) == "你好E=mc^2 世界x=1链接"
    assert MiddleJson.from_json(result.middle_json.to_json()).to_json() == result.middle_json.to_json()


def test_pipeline_graceful_degradation_on_engine_failure() -> None:
    """单块失败保留原文，不中断整本翻译。"""
    middle = _middle(
        _page(
            0,
            _text_block(TextSpan(type="text", content="good")),
            _text_block(TextSpan(type="text", content="bad")),
        )
    )
    engine = FakeEngine({"good": "好"}, fail={"bad"})
    result = translate_middle_json(middle, _config(), engine=engine)
    assert result.stats.translated == 1
    assert result.stats.failed == 1
    assert inline_text(result.middle_json.pages[0].blocks[0].content) == "好"
    assert inline_text(result.middle_json.pages[0].blocks[1].content) == "bad"


def test_pipeline_cache_hit_on_second_run(tmp_path: Any) -> None:
    """第二次运行全部命中缓存，不再调用引擎。"""
    middle = _middle(_page(0, _text_block(TextSpan(type="text", content="Hello"))))
    cache = TranslationCache(tmp_path / "cache.sqlite")
    first = translate_middle_json(middle, _config(), engine=FakeEngine({"Hello": "你好"}), cache=cache)
    assert first.stats.cache_hits == 0
    second_engine = FakeEngine({})
    second = translate_middle_json(middle, _config(), engine=second_engine, cache=cache)
    assert second.stats.cache_hits == 1
    assert second_engine.calls == []
    assert inline_text(second.middle_json.pages[0].blocks[0].content) == "你好"


def test_pipeline_cache_failure_keeps_translation() -> None:
    """缓存读写故障降级为无缓存路径，不丢弃已成功的译文。"""

    class BrokenCache:
        def get(self, cache_key: str) -> str | None:
            raise OSError("cache db unreadable")

        def set(self, cache_key: str, source_text: str, translation: str) -> None:
            raise OSError("cache db unwritable")

    middle = _middle(_page(0, _text_block(TextSpan(type="text", content="Hello"))))
    result = translate_middle_json(middle, _config(), engine=FakeEngine({"Hello": "你好"}), cache=BrokenCache())
    assert result.stats.translated == 1
    assert result.stats.failed == 0
    assert result.stats.cache_hits == 0
    assert inline_text(result.middle_json.pages[0].blocks[0].content) == "你好"


def test_pipeline_progress_callback() -> None:
    """进度回调按完成单元数递增报告。"""
    middle = _middle(
        _page(
            0,
            _text_block(TextSpan(type="text", content="A")),
            _text_block(TextSpan(type="text", content="B")),
        )
    )
    engine = FakeEngine({"A": "甲", "B": "乙"})
    events: list[tuple[int, int]] = []
    translate_middle_json(middle, _config(), engine=engine, progress_callback=lambda done, total: events.append((done, total)))
    assert events[-1] == (2, 2)
    assert [done for done, _ in events] == sorted(done for done, _ in events)


# ---------------------------------------------------------------- 配置


def test_config_rejects_invalid_values() -> None:
    """并发数拒绝布尔，语言拒绝空串，缺连接参数时报错。"""
    with pytest.raises(ValueError, match="max_concurrency"):
        TranslateConfig(max_concurrency=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="language"):
        TranslateConfig(lang_out="   ")
    with pytest.raises(ValueError, match="base_url"):
        TranslateConfig(base_url="").require_credentials()
    with pytest.raises(ValueError, match="model"):
        TranslateConfig(model="").require_credentials()
    # api_key 可留空（本地推理无需鉴权）
    TranslateConfig().require_credentials()
    assert TranslateConfig(api_key="k", base_url="u", model="m").resolved_cache_path
    assert TranslateConfig(api_key="k", cache_path="/tmp/x.sqlite").resolved_cache_path == "/tmp/x.sqlite"
