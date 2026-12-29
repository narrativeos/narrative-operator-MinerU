# Copyright (c) Opendatalab. All rights reserved.
"""双栏字典式词目列表的表格路由收窄（item 428：42 卷韵书索引段行切分丢失）。"""

from __future__ import annotations

import numpy as np

from mineru.backend.analysis.pdf import tables
from mineru.types import BlockType


def _dense_list_page(
    height: int = 620,
    width: int = 140,
    bands: int = 30,
    pitch: int = 19,
    band_height: int = 10,
    top: int = 24,
) -> np.ndarray:
    """白底等距密排文本行带：每带内放确定性的字块，模拟词目列表的栏体。"""
    image = np.full((height, width, 3), 255, dtype=np.uint8)
    for i in range(bands):
        y0 = top + i * pitch
        if y0 + band_height >= height:
            break
        # 确定性字块：按行号错位排布，避免整带同墨。
        for k in range(0, width - 24, 14):
            offset = (i * 5 + k) % 6
            image[y0 + offset : y0 + band_height - offset % 3, k : k + 9] = 30
    return image


def _table_block(bbox: list[float], angle: int = 0) -> dict:
    block = {"type": BlockType.TABLE, "index": 1, "bbox": bbox, "angle": angle}
    return block


def test_dense_wireless_list_is_demoted_to_text() -> None:
    """无表线、等距密排的待识别表格收窄回目录行切分。"""
    image = _dense_list_page()
    blocks = [_table_block([0.05, 0.03, 0.95, 0.97])]
    tables._demote_wireless_dense_list_tables([blocks], [image])
    assert blocks[0]["type"] == BlockType.INDEX


def test_wired_table_keeps_table_route() -> None:
    """带横竖表线的表格骨架不降级，保持原表格路由。"""
    image = _dense_list_page()
    image[120:122, :] = 20
    image[320:322, :] = 20
    image[:, 60:62] = 20
    blocks = [_table_block([0.05, 0.03, 0.95, 0.97])]
    tables._demote_wireless_dense_list_tables([blocks], [image])
    assert blocks[0]["type"] == BlockType.TABLE


def test_sparse_irregular_content_keeps_table_route() -> None:
    """行带不足或行距不齐的候选不降级。"""
    sparse = _dense_list_page(bands=4)
    blocks = [_table_block([0.05, 0.03, 0.95, 0.97])]
    tables._demote_wireless_dense_list_tables([blocks], [sparse])
    assert blocks[0]["type"] == BlockType.TABLE

    irregular = _dense_list_page(pitch=19, bands=16)
    irregular[320:420] = 255  # 中段整段留白，制造超大间距
    blocks = [_table_block([0.05, 0.03, 0.95, 0.97])]
    tables._demote_wireless_dense_list_tables([blocks], [irregular])
    assert blocks[0]["type"] == BlockType.TABLE


def test_tiny_crop_keeps_table_route() -> None:
    """低于收窄下限的小裁图不做行带分析。"""
    image = _dense_list_page(height=100, width=120, bands=4, pitch=19)
    blocks = [_table_block([0.05, 0.03, 0.95, 0.97])]
    tables._demote_wireless_dense_list_tables([blocks], [image])
    assert blocks[0]["type"] == BlockType.TABLE


def test_wide_dense_table_keeps_table_route() -> None:
    """宽大的多行密排裁图（高宽比 < 3）更像真实表格，不降级。"""
    image = _dense_list_page(width=420)
    blocks = [_table_block([0.05, 0.03, 0.95, 0.97])]
    tables._demote_wireless_dense_list_tables([blocks], [image])
    assert blocks[0]["type"] == BlockType.TABLE


def test_filled_table_is_not_touched() -> None:
    """已持有内容的表格不参与收窄。"""
    image = _dense_list_page()
    block = _table_block([0.05, 0.03, 0.95, 0.97])
    block["content"] = "<table><tr><td>稻田</td><td>94</td></tr></table>"
    tables._demote_wireless_dense_list_tables([[block]], [image])
    assert block["type"] == BlockType.TABLE


def test_rotated_table_keeps_table_route() -> None:
    """旋转表格另有方向与竖排路径，收窄不碰。"""
    image = _dense_list_page()
    blocks = [_table_block([0.05, 0.03, 0.95, 0.97], angle=90)]
    tables._demote_wireless_dense_list_tables([blocks], [image])
    assert blocks[0]["type"] == BlockType.TABLE


def test_all_demoted_leaves_recognition_without_tasks() -> None:
    """整页表格全部收窄时识别入口不再创建任务，文本块原样留在 model_list。"""
    image = _dense_list_page()
    blocks = [_table_block([0.05, 0.03, 0.48, 0.97]), _table_block([0.52, 0.03, 0.95, 0.97])]
    tables._apply_medium_table_recognition(None, [blocks], [[]], [image])
    assert all(block["type"] == BlockType.INDEX for block in blocks)
