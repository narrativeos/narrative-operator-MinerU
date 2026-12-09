# ADR-0046: MinerU / MinerU-Popo 分工边界契约

- 状态: Accepted
- 日期: 2026-12-09
- 范围: 两个仓库共同遵循——本仓（MinerU fork）与 `narrative-operator-MinerU-Popo`（Popo fork）
- 正本: 本文件；Popo 侧副本 `docs/mineru-boundary.md` 随本文件同步，改契约时两仓同轮提交
- 关联: [ADR-0039 D6](./0039-upstream-sync-deferrals.md)（DocVortex fork 维护）、
  [middle-json 协议](../middle-json/current-medium.md)、Popo `docs/node_block_id_spec.md`、
  Popo `docs/architecture.md`

## 1. 裁决的分工原则

MinerU 与 MinerU-Popo 的职责按一句话切分：

> **MinerU 负责最大化识别版面信息；MinerU-Popo 负责最大化把识别产物整理为结构化数据。**

展开成判定标准——任何新能力、新字段、行为变更，先回答：

- 答案能否只看**一页 + 局部上下文**（几何、字符、行框、邻块）就成立？成立 → 归 MinerU，
  产出是**识别证据**。
- 答案是否需要**跨页 / 全档**的身份、聚合、顺序或层级判断？需要 → 归 Popo，产出是
  **组织结论**。

证据可以错（下游可纠偏、可复测），结论必须可溯源（回到证据块）。两句话的推论：MinerU 不猜
文档结构，Popo 不重做页面识别。

## 2. 唯一交接物

交接面只有一个：**MinerU 的结果包**，Popo 不依赖 MinerU 的进程、配置或私有接口。

交接包形态（MinerU 4.4 起 `mineru-kit parse --format package`，即 `ParseResult.save(writer, extras=False)`）：

```text
<doc 目录>/
├── middle_json.json    # docvortex MiddleJson v2.0（schema: "docvortex.middle"）
└── images/             # 物化素材，middle_json 内的相对路径引用
```

交接包之外的产物（`markdown.md`、`structured_content.json`）属于 MinerU 自有出口，
**显式传参才输出**：`--format zip`（完整结果包）或 `ParseResult.save()` 默认 `extras=True`。
既有能力不变：markdown 仍是 CLI 默认，zip 仍是全量形态；`package` 是给 Popo 下游的
裁剪形态，不改变任何已有消费方看到的东西。

Popo 支持的目录形态（`post_processing/label_normalization.py::MineruReader`）：平铺、
`<doc_id>/`、`<doc_id>/hybrid_auto/` 三种。zip 导出解包后落入其中一种即可。

契约版本基线：MiddleJson `schema_version: 2.0`；MinerU `4.4.0+narrative` 起；Popo 以
`node_block_id_spec.md` 记载的 4.x reader 为唯一输入路径（无 legacy 兼容分支）。

## 3. 字段所有权

| 字段 | 所有权 | 语义 | 变更规则 |
|---|---|---|---|
| `block_id` | MinerU | v5 UUID，name-based 确定性派生，跨运行稳定 | Popo **直读透传，不改写**；MinerU 改派生规则即改契约，须走本 ADR 修订 |
| `bbox` / 行框 / 几何 | MinerU | 归一化 0..1，页面坐标系 | Popo 只消费，不改写、不反推 |
| `content`（InlineSpan） | MinerU | 识别出的文本与样式 | Popo 只读拼接；不改字、不补 OCR |
| `equation` LaTeX / 表格 HTML | MinerU | 识别产物的专用字符串语义 | Popo 只判断表格的**组织身份**（是否同表、如何拆分），不改单元格内容 |
| `continues_prev` | MinerU | 跨页续接的**证据标记**（DocVortex 确定性后处理写入；续文保留原页/bbox/索引） | MinerU 只打标记不物理合并；是否续接、如何续由 Popo 的截断分析裁决 |
| `mineru_page_types` | MinerU | 页面类型**先验**（`extensions`，0-based） | Popo 交叉验证后可推翻，但推翻是文档角色裁决，不回写 MinerU 产物 |
| `paragraph_title.level` | MinerU | 识别先验（版面模型给出的全局层级） | Popo 建树时可纠偏；MinerU 的 `llm_aided` 定级见 §5 |
| `extensions.mineru`（tier / parse_mode） | MinerU | 实际执行档位的记账 | Popo 不消费，透传不校验 |
| `node_id` / `block_index` | Popo | 见 §4 三层 ID 铁律 | MinerU 不感知 |

## 4. 三层 ID 铁律

（成文出处：Popo `docs/node_block_id_spec.md`；此处为跨仓摘要，冲突时以该 spec 的完整表述为准。）

| 层 | 标识 | 来源 | 规则 |
|---|---|---|---|
| MinerU 块 | `block_id` | middle_json 原生 | 最细粒度，全局可回查 MinerU 产物 |
| Popo 块 | `block_index` | Popo 管线按阅读序分配 | 内部用，不出现在树节点字段 |
| Popo 节点 | `node_id` | Popo 命名空间派生 | 聚合 1..N 个 block；**永 != 任何 block_id** |

跨仓溯源链：Popo 树节点 → `block_ids` → MinerU `middle_json.json` 的块。这条链是
D6 里 `block_id` 由 fork 维护而不回流上游的原因：**它是 MinerU 侧为下游生产记账的字段，
上游没有对应契约需求**。

## 5. 裁决：`llm_aided` 两特性是 MinerU 孤军模式的补偿

MinerU 的 `llm_aided.features.title_leveling` 与 `llm_aided.features.cross_page_table_cell_merge`
（外部 LLM，默认关）与 Popo 的标题层级分析、表格截断分析**回答同一问题**。裁决：

- **全链路（MinerU → Popo）时两个特性关**（维持默认）。识别侧只交证据：`continues_prev`、
  未合并的表格碎片、版面模型给的先验 level。组织判断归 Popo——它看得到全档，且判断可经
  gold 门禁回归。两个 LLM 各答一遍时，MinerU 的定级/合并会以"事实"的面目进入 Popo，
  错答比缺答更贵。
- **MinerU 单独出口时（直接 Markdown / EPUB 交付，无 Popo 下游）可以开**。它们是 MinerU
  对没有 Popo 的消费者的自我兜底，不是与 Popo 并行的第二套组织系统。
- 判据是**下游是谁**，不是文档类型。部署侧同一份配置不要既导出 MinerU 增强 Markdown 又
  把 middle_json 喂给 Popo。

## 6. 双 Markdown 的归属

两个系统都产出 Markdown，目的不同，不算职责重复，但消费方必须知道读哪份：

| 产物 | 归属 | 语义 | 适合 |
|---|---|---|---|
| MinerU `markdown.md` | MinerU | 忠实版面回放：逐页、保留原框与渲染保真度 | 人工校对识别质量、比对原书版式 |
| Popo `markdown.md` | Popo | 树结构阅读序：TOC 对齐、章节聚合后的连续文档 | 检索、切分、MCP 推送等下游消费 |

下游默认拿 Popo 的树序 Markdown 做结构化消费；MinerU 的 Markdown 是识别侧的验收材料。
需要改任一产物的结构语义时改各自仓库，**不需要**对方知情；改 middle_json 才需要。

## 7. 双向护栏

**MinerU 不该做的**（防止"识别最大化"长成"组织越权"）：

- 不做文档树 / TOC / 摘要 / 章节切分——这些是 Popo 的建树与对齐产物。
- 不把 `continues_prev` 升级为跨页物理合并（`llm_aided` 的跨页表格合并除外，且见 §5 的开关裁决）。
- 不改写已发布块的 `block_id` 语义；新增块的派生规则变更走本 ADR 修订。
- 不因下游是 Popo 就把 `mineru_page_types` 修成"文档角色"——它是页面外观先验，角色裁决在 Popo。

**Popo 不该做的**（防止"整理最大化"反吃识别）：

- 不重新识别：不补 OCR、不改 bbox、不重写 `block_id` / `content`——只聚合与判断组织身份。
- 不质疑纯识别事实（公式内容、单元格文字）；跨页表格的"是否同表"属于组织身份，可判。
- 推翻 MinerU `page_type` 时记为分歧证据（供 MinerU 侧回流改进识别），不静默覆盖后丢弃。
- 不为省事要求 MinerU 加字段：先走 §1 判定标准，证据类字段加在 MinerU，结论类字段留在 Popo。

## 8. 演进流程

- **新能力定归属**：按 §1 判定标准裁决；拿不准时按"能不能只看一页回答"测试，仍拿不准
  进两仓联合评审，不落单边默认值。
- **改契约**：改 middle_json 字段语义 → 先修本 ADR（MinerU 仓），同步 Popo 副本，两仓
  同轮提交；Popo 侧若涉及建树顺序/阶段名，另按 `docs/architecture.md` 的维护契约同步。
- **分歧台账**：Popo 推翻 MinerU 先验的案例积累为证据（`toc-self-learning-loop` 的规则
  蒸馏之外，识别侧质量问题回流 MinerU 的模型与后处理评估）。
- **回流边界**：MinerU 的识别质量改进可回流 DocVortex / MinerU 上游；`block_id` 与本文
  契约不回流（§4 的裁决）。Popo 的规则包迭代不回流上游 MinerU-Popo。

## 9. 反例自检（边界是否还成立的试金石）

- 一段文字跨页续排：MinerU 交两个块 + 后块 `continues_prev=True`；是否续、续到哪由 Popo
  截断分析判。若 MinerU 直接并了一段 → 越权（§7）。
- 一张表跨页断成两半：MinerU 交两个 `table` 块原样 HTML；Popo 判"同表"并记 `merged_block_ids`。
  若 MinerU 的 `llm_aided` 已合并 → 全链路下违反 §5。
- 无编号的章节标题：MinerU 交 `paragraph_title` + 先验 level；Popo 的建树与编号修复
  （R50 系规则）定树中层级。MinerU 加 TOC → 越权。
- 印章 / 版式噪声：MinerU 按识别规则处理（专用 det、页面附属块）；Popo 把它归入
  supplements 或噪声清洗，不回头要求 MinerU 认识"它是什么角色"。