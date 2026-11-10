# 开发陷阱

本页描述当前 4.1 系列的实现边界；历史设计和旧 API 不能作为兼容性承诺。

## 不同入口有不同的默认档位

Doclib 主动解析 PDF/图片按 Standard → Basic 选择质量档位。Tasks 及 Gradio 按
Standard → Basic → Flash → Advanced 选择；仅开放 Advanced 时才默认选择它。
原生文档、已有缓存读取与硬件推荐各有独立规则，见 [档位](tiers.md)。不要复用名称相似但语义不同的选择器。

## 产品档位与模型后端分开

公开解析入口使用 tier；small_backend 与 VLM engine 是独立模型配置。
不恢复 `--backend`、`model.stack` 或旧 backend 别名。远程 VLM 是 OpenAI 兼容推理服务，
与接收文档的 V1 Tasks 服务不同；vLLM 只是部署选择之一。

## 历史兼容只在缓存读取边界

ParseResult 与 HTTP/ZIP 严格验证共享 schema 2.0。旧格式只通过 Doclib 的
`read_cached_middle_json(path)` 转换。缓存读取、覆盖、命中和 compaction 必须使用同一入口。
修改几何或素材后同时验证序列化、素材引用和真实导出，不能只比较结构数量。

## 错误与取消不能跨层套用

公共 Tasks 错误只有 code、message 和可选 param；内部 CLI/Doclib 仍保留 type 分类。
file-parse 的状态和错误对象另有契约。`retryable/user_action/docs_url` 是待讨论扩展，不能假定响应已经包含。
HTTP 200 不代表任务解析成功；客户端等待超时不代表取消。底层不可中断计算允许收尾，迟到结果不得覆盖取消终态。

## 发布后的接口变更需要迁移说明

4.x 已是正式发布系列。集成依赖应固定经过验证的版本；破坏性变更同步更新双语迁移文档、
Tasks/SDK 消费者和测试。不能因 HTTP 仍为 `/v1` 就假定不同 MinerU 版本协议兼容。

## 大幅面页面的正文字高由页面点尺度决定

整页拍平送 OCR 检测时，字高约等于「字号 × 960 ÷ 页面长边(pt)」：960 是 det 的 `limit_side_len`
（`limit_type="max"`）。A4 上 10.5pt 正文约 12px；1772×3347pt 的大幅面上只剩约 3px，检测只能找到
标题。关键是这一步把渲染缩放约掉了——实测同一张大幅面页，渲染被上限压到 75dpi 与不被压到（200dpi）
送检都只得 1 个框，所以**提高 dpi 或放开渲染长边上限都不改变结论**，真正量的是页面在点空间里的尺度。
反过来，同一页若整页被判为图块、按块裁切识别，就不拍平，也不受此限制：实测那条路径 46 行正文全部识出。
渲染入口现在对这类页面记一条事实（`mineru/backend/analysis/pdf/images.py`
`log_page_geometry_resolution_bound`），只报页面尺度、缩放来源与字高估算，不断言正文丢失。

## 混排文档：默认已按页选分支，显式模式仍然字面执行

`ocr_mode="auto"` 过去对整本分类一次，前半扫描后半 born-digital 的文档会被整本判成 txt，而 flash 的
txt 分支不加载 OCR 模型（ADR-0041），扫描段就一个字都不出。现在 flash + `auto` 按页定分支（ADR-0042）：
整页位图且无文字层的页走 OCR，其余页保留文字层结果。实测《山东年鉴2019》前 45 页从 10,995 字/41 空页
变成 25,836 字/0 空页；矢量段仍是 10,995，没有为扫描页牺牲别的页。

仍然成立的三条：

- **显式 `ocr_mode=txt` 字面执行，不回退**（同一文档实测 10,995 字/41 空页）。要用默认的智能就留 `auto`。
- **按页分支对所有档位都生效**（ADR-0042 D3），但机制不同：flash 是两条代码路径，medium 及以上是
  同一趟推理按窗口切换配置。12 页混排子集上 `basic:auto` 从 9,116 升到 12,196、`standard:auto` 从
  6,983 升到 9,303，空页都归零。**不要拿换档位当回退手段**（换档位改的是模型配置，不是丢字的原因）。
- **代价**：含扫描页的文档在 flash + `auto` 下比整本强制 `ocr` 慢（实测 20.1s vs 13.2s，45 页）。

判断某页为什么是这个结果，读产物别猜：`extensions.mineru_pdf_pages.pages[输出页索引]` 给出这一页在
原始 PDF 里的样子（`text_layer_chars`、`image_coverage`、`raster_only`、`source_page_idx`）和**当时实际跑的
分支** `parse_mode`；文档级 `extensions.mineru` 记的是整本分类结果，混排跑法下它不等于每页的分支。
通道侧参数名统一叫 `ocr_mode`，词表在 `mineru.types.OCR_MODES`。**doclib 故意没有这个参数**：它的解析
身份是内容哈希 + tier + 页范围，里面本就没有任何引擎旋钮，硬加不是产物翻倍就是静默命中旧产物
（[ADR-0043](decisions/0043-doclib-no-engine-options.md)）。doclib 因此始终按服务端 `auto` 执行——默认质量
不受损，少的是覆盖默认的能力；要强制 `txt`/`ocr` 请走 Tasks/jobs 或 SDK。

## 页范围会改变分支吗（已收口）

过去同一页在不同页范围下产出差异很大（p42：2,933 / 1,441 / 3,271），因为分支由采样式的整本分类决定，
换页范围等于换采样集。按页选分支后同一页在四种页范围下都是 2,677–2,679 且分支稳定。做回归基线时仍要
**把页范围写死在用例里**：残留有窗口合并边界的 ±2 字差异，别把它当回归。

## 代码约定

新增函数提供中文说明和必要类型注解；MinerU 内部使用相对导入。公开 API import 不触发重模型加载。
模块导入不读取配置或创建服务。Issue 关联使用 `Refs #n`，不使用自动关闭关键词。

共享词表只定一份：tier 用 `mineru.types.Tier`／`TIERS`／`validate_tier`，OCR 模式用
`OcrMode`／`OCR_MODES`／`validate_ocr_mode`。通道自己写一遍 `Literal["auto", "txt", "ocr"]`
会让新取值只加在一处而其余静默不变；`tests/unittest/test_channel_parity_ocr_mode.py` 拦住这种写法。
