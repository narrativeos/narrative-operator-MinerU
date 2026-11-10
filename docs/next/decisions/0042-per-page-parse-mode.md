# ADR-0042: 按页决定解析分支，并把 PDF 原始事实写进输出

- 状态: Accepted（S1 已落地；S2 待实现）
- 日期: 2026-11-10
- 关联: [ADR-0041](./0041-tasks-jobs-coexistence.md)、[ADR-0024](./0024-no-flash-tier.md)、[backlog D-21](../backlog.md)、[backlog D-22](../backlog.md)

判据是**对这份 PDF 的还原有多准**，不是「默认设置下跑了多少字」。本 ADR 把 D-21 的选择定下来，
并规定输出里必须能看到做这个判断所需的原始事实。

## 背景

`ocr_mode="auto"` 对整本分类一次。`classify()` 是**采样**式的（DocVortex 取若干页聚合信号），
混排文档可能整本判成 `txt`；而 flash 的 `txt` 分支走 DocVortex 原生模型，**不加载 OCR 模型**
（ADR-0041），于是没有文字层的页一个字都不出。这不是识别质量问题，是分支选错。

实测《山东年鉴2019》前 45 页（41 页无文字层、4 页有文字层，文本层合计 11,694 字）。探针是
`scripts/probe_pdf_fidelity.py`，`flash:adaptive` 那一行是「按页选模式」的**离线仿真**：按每页文字层
字符数决定该页走 `txt` 还是 `ocr`，把连续同模式的页合成一段跑完。

| 配置 | 总字符 | 矢量段 / 文本层 | 扫描段 | 空页 | 顺序相似度 | 秒 |
|---|---|---|---|---|---|---|
| `flash:auto` | 10,995 | 10,995 / 11,694 | **0** | **41** | 0.025 | 8.2 |
| `flash:txt` | 10,995 | 10,995 / 11,694 | 0 | 41 | 0.025 | 6.4 |
| `flash:ocr` | 20,971 | **6,133** / 11,694 | 14,838 | 0 | 1.000 | **18.1** |
| `basic:ocr`（参照） | 20,971 | 6,133 / 11,694 | 14,838 | 0 | 1.000 | 12.9 |
| `basic:auto` | 9,917 | 8,754 / 11,694 | 1,163 | 8 | 0.347 | 9.1 |
| **`flash:adaptive`** | **25,836** | **10,995** / 11,694 | **14,841** | **0** | 0.936 | **10.5** |

三个结论：

1. **按页选模式两头都不亏**：矢量段保持 10,995（与 `txt` 相同），扫描段拿到 14,841（与 `ocr` 相同），
   没有任何一页为空。两种文档级设置都各牺牲一段。
2. **它也最便宜**：10.5s，比强制 `ocr` 的 18.1s 少 42%——扫描段才付 OCR 的钱。
3. **「换高档位」不是解药**：`basic:auto` 只有 9,917 字，比 flash 的 `auto` 还低。别拿档位当回退手段。

顺序相似度对 `basic:ocr` 计算，而参照本身在矢量段是**更差**的一列（OCR 比文字层少 4,861 字），
所以 `flash:adaptive` 的 0.936 有一部分是「它比参照多了文字」造成的，不能读成「还原差 6%」。
矢量段更硬的对照是那一列 `/文本层`：原生 `txt` 路径取回 11,694 中的 10,995，即 94%——**连纯文字层
页面也不是满还原**，这一段差在切分与顺序合并，属于另一条待办，不在本 ADR 范围内。

## 决策

### D1 flash 的 `auto` 按页决定解析分支（S2，待实现）

`tier=flash` 且 `ocr_mode=auto` 时，逐页决定：该页文字层字符数 > 0 走原生 `txt` 分支，
否则走 OCR 分支；同模式的连续页合成一段执行，`model_list` 按输出页索引归位。OCR 模型只在
**至少有一页需要**时加载。依据是上面的表，而不是风格偏好。

边界：

- 显式 `ocr_mode=txt|ocr` 保持文档级语义，不静默改用户选定的分支。
- 其他 tier 不承诺按页分支：它们的 `txt`/`ocr` 差别是同一趟推理里的检测配置，不是两条代码路径。
  `basic:auto` 在混排文档上明显偏坏（9,917），但它是不是该改成「存在 raster-only 页即整本按 `ocr`」
  需要先复核那条分支到底在扫描页上做了什么，本 ADR 不先定。
- 每页的分支选择必须写进输出（D2 的 `parse_mode` 字段），否则结果不可复核。

### D2 输出带页级 PDF 原始事实（S1，已落地）

`PageInfo` 是严格模型，只有 `page_idx` 与 `blocks`，页级信息不能塞进页对象。沿用
`extensions["mineru_page_types"]` 的先例，新增文档级扩展：

```json
"extensions": {
  "mineru_pdf_pages": {
    "version": 1,
    "pages": {
      "0": {
        "width_pt": 870.0, "height_pt": 1205.04, "rotation": 0,
        "text_layer_chars": 0, "image_coverage": 1.0, "raster_only": true,
        "source_page_idx": 40, "parse_mode": "txt"
      }
    }
  }
}
```

键是**输出页索引**，`source_page_idx` 是原始 PDF 页索引（`page_range` 抽页时两者不同，remap 与
`docvortex_layout` 同一时机）。字段是事实不是结论：

| 字段 | 来源 | 含义 |
|---|---|---|
| `width_pt` / `height_pt` / `rotation` | `PDFDocument.page_size` / `page_rotation` | 未考虑旋转的页面尺寸与标准旋转角 |
| `text_layer_chars` | `PDFDocument.page_char_count` | 页面自带文字层字符数；0 即没有文字层 |
| `image_coverage` | `PDFDocument.get_page_image_bboxes` | 点阵图 bbox 面积和占页面积比例，不合并重叠 |
| `raster_only` | 派生 | `text_layer_chars == 0` 且覆盖 ≥ 0.5 |
| `parse_mode` | 执行时记录 | 该页当时走的分支（`txt` / `ocr`） |

只读 DocVortex 公开 API，不碰私有模块；结构由 `mineru.backend.analysis.pdf.page_facts` 严格校验，
并挂在 `validate_mineru_metadata` 这一消费点上。代价实测 13.2 ms/页（521 页 6.9s），相对 flash 原生
`txt` 的约 200 ms/页是个位数百分比；实现 D1 后同一个 `page_char_count` 就是按页选分支的输入，
不必二次读取。

## 验证

- S1：`tests/unittest/test_pdf_page_facts.py`（13 例）覆盖 raster-only 判定、读不动的页**缺席而不是记 0**
  （记 0 会被当成选分支依据）、版本号与严格校验、`page_index_map` remap、扩展落点。
- 端到端实测：`page_range=41-43` 的产物里 `mineru_pdf_pages` 三页分别为「无文字层 + 覆盖 1.0 +
  raster_only + 当时 `parse_mode=txt`」与两页「2,830 / 2,770 字 + 覆盖 0.005」，`source_page_idx` 正确
  落在 40/41/42；`PageInfo` 字段仍是 `['blocks', 'page_idx']`，共享 schema 未动。
- 还原度矩阵由 `scripts/probe_pdf_fidelity.py` 复现，探针带 `--adaptive` 与 `--json` 明细。

## 后果

- D-21 的「分段解析」不再是唯一手段；S2 落地后混排文档在默认设置下就是可还原的，分段只作为
  显式控制保留。
- 输出里多了可复核的选分支依据，`middle_json` 体积按每页约 150 字节增长。
- D-22（同页在不同页范围下产出不同）必须先解决：按页选分支要求「某一页的结果不取决于它跟谁同窗」，
  否则 S2 的收益不可复现。该项在 S2 之前完成。
