# Parse Jobs

页码规范与历史结果兼容说明见 [PDF 页码范围规范](../page-ranges.md)。

状态: Draft
读者: API 使用者、服务端开发者、SDK 开发者
范围: 解析任务创建、查询和轮询
来源: 由根目录旧 Unified API 底稿迁移整理而来

## 任务模型

Parse Job 是一次文档解析请求，可以包含一个或多个输入文件。任务创建后进入队列，服务端按 `tier`、文件类型和当前可用解析能力选择具体引擎。

Job 状态:

| 状态 | 含义 | 终态 |
|------|------|:--:|
| `queued` | 已创建，等待调度。 | 否 |
| `running` | 至少一个文件正在解析。 | 否 |
| `completed` | 全部文件解析成功。 | 是 |
| `partial` | 部分文件成功，部分文件失败。 | 是 |
| `failed` | 全部文件失败。 | 是 |
| `canceled` | 用户取消。 | 是 |

客户端应把 `completed`、`partial`、`failed`、`canceled` 都视为终态。

## 与 Tasks 的关系（本地 Server）

本地 Server 同时挂 Tasks 路由与 jobs 路由。jobs 是 Tasks 之上的**只读投影**：任务状态只有
一份，由 Tasks 内核持有，jobs 不维护第二个状态机，也不自己抢占执行。

- **ID 同源**：`job_id` 就是 `task_id`。`GET /v1/tasks/{job_id}` 与 `GET /v1/parse/jobs/{job_id}`
  查的是同一个任务，只是词表不同：jobs 用 `queued`，Tasks 用 `pending`／`running`；两边都
  以同一集合收尾。翻页与幂等只按自己那套词表做。
- **只有 jobs 面有的**：队列已满时提交返回 429 `queue_full`；回执与详情带 `queued_ahead`；
  跨重启仍可查到记录。Tasks 面本身不提供这三者。
- **重启语义**：启动时把未结束的记录标为中断（`server_restarted`）并释放准入名额，不自动
  续跑。镜像里只存选项与文件名，不够重建原始请求，所以上游那套「恢复排队作业」在本地
  Server 不存在，也不会假装恢复。
- **列表范围**：`GET /v1/parse/jobs` 列出 Tasks 里还活着的记录，再加镜像里留存的记录（**含
  已结束的**），直到被保留期回收。因此刚重启完，列表里会看到一批 `failed`；它们就是启动
  恢复扫掉的跨重启残留，不是新失败。
- **跨重启记录的详情形状**：只存在于镜像里的记录，`status` 为 `failed`、`progress` 为 `null`；
  `files` 由镜像载荷里的文件名单合成（无名单时按 `file_count` 占位），每条目 `status` 为终态、
  `error` 带着中断原因（例如 `server_restarted`）。错误仍挂在逐文件条目上，**不引入作业级
  `error`**，两面形状不分叉。镜像记录没有可下载产物，因此 `file_id` 为 `null`，
  `output_files` / `parse` 也为 `null`（去取不存在的产物只会得到 404）。
- 本文明写的 fork 扩展（`layout_quality`、`layout_pdf`、`translate`、页级进度、`model_status`、
  `queued_ahead`）只在 jobs 面提供，不反向加到 Tasks 契约上。

## POST `/v1/parse/jobs`

创建解析任务。

```json
{
  "files": [
    {
      "source": {
        "type": "file_id",
        "file_id": "file-01HXYZ123ABCDEF"
      },
      "page_range": "1-10"
    }
  ],
  "tier": null,
  "ocr_mode": "auto",
  "output_formats": ["markdown", "middle_json", "structured_content", "zip"],
  "callback": {
    "url": "https://your.app/mineru-webhook",
    "secret": "abc123"
  }
}
```

顶层字段:

| 字段 | 类型 | 必填 | 默认 | 说明 |
|------|------|:--:|------|------|
| `files` | array | 是 | 无 | 至少 1 个，最多由 access level 决定。 |
| `tier` | string 或 null | 否 | `null` | 当前服务支持的 tier 或 `null`。省略或传 `null` 表示使用默认选择策略；完整 tier 语义见 [解析 Tier](../tiers.md) 与 [ADR-0024](../decisions/0024-file-type-tier-normalization.md)。HTML 输入自动路由到 HTML 解析器。 |
| `ocr_mode` | string | 否 | `"auto"` | 本次任务的解析模式：`auto` 逐页选分支、`txt` 整本用文字层、`ocr` 整本强制 OCR。覆盖所有 tier，沿用底层 PDF/图片解析语义；其他格式使用各自的固定解析路径。非法值或 `null` 返回 HTTP 400。 |
| `output_formats` | array | 否 | `["markdown"]` | 请求产物格式。 |
| `callback` | object | 否 | `null` | Webhook 回调配置，官方 API registered 用户可用。 |
| `translate` | object | 否 | `null` | fork 扩展（仅 Local Parse Server）：请求翻译时，文本类产物与 `layout.pdf` 基于译文。见 [translate](#translatefork-扩展仅-local-parse-server)。 |

`ocr_mode` 在同一任务的文件间共用，任务之间独立。省略时固定使用 `auto`；Local Parse Server 不再通过启动参数设置全局 OCR 模式。

`auto` 下分支是**逐页**定的（ADR-0042）：整页是位图且没有文字层的页走 OCR 分支，其余页保持原有分支。显式
`txt`/`ocr` 是整本字面执行，不会回退。每页实际跑了哪条分支以及为什么，见[每页跑了哪条分支](#每页跑了哪条分支fork-扩展)。

HTML job 固定使用静态 `auto` 正文选择，不执行 JavaScript，也不下载页面引用的远程图片。URL source 的来源 URL
会用于解析相对链接；本地 source 的相对图片仅允许位于源 HTML 的安全根目录内。

### `files[]`

| 字段 | 类型 | 必填 | 说明 |
|------|------|:--:|------|
| `source` | object | 是 | 文件来源。 |
| `page_range` | string | 否 | 仅针对单个 PDF 文件的页码范围；图片及其他非 PDF 输入显式传入时返回 `page_range_invalid`。 |

### Source 类型

`file_id` 引用已经存在的 File:

```json
{
  "type": "file_id",
  "file_id": "file-01HXYZ123ABCDEF"
}
```

`url` 由服务端拉取文件，并在内部转为 File:

```json
{
  "type": "url",
  "url": "https://example.com/doc.pdf"
}
```

`inline` 用于小文件内嵌，`data` 是 base64 字符串:

```json
{
  "type": "inline",
  "name": "scan.jpg",
  "data": "base64..."
}
```

`local` 仅 Local Parse Server 支持:

```json
{
  "type": "local",
  "path": "/data/docs/report.pdf"
}
```

Source 字段约束:

| `type` | 必填字段 | 约束 |
|--------|----------|------|
| `file_id` | `file_id` | File 必须存在、属于当前租户，且 `purpose` 适合解析。 |
| `url` | `url` | 官方 API 只允许公网 URL；拒绝私有网段、链路本地和 cloud metadata 地址。 |
| `inline` | `name`、`data` | base64 解码后字节数默认不超过 1MB。 |
| `local` | `path` | 仅本地 server 支持；只有 `features.sources` 包含 `local` 时可用。 |

客户端应以 `GET /v1/health` 返回的 `features.sources` 作为当前部署实际允许的 source 类型。

Local Parse Server 的 source 策略由启动参数决定:

- `--allow-local-source` 控制是否允许 `local` source；未开启时拒绝 `local` source，开启后允许读取 server 进程权限范围内的任意本地路径。
- `--max-inline-bytes` 控制 `inline` source 解码后的最大字节数，默认 1MB。
- `--allow-http-source` 控制 `url` source 是否允许 `http://`；默认只允许 `https://`。

### 文件级解析字段

| 字段 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `page_range` | string | `null` | PDF 页码范围。省略或传 `null` 表示解析整个文件；图片及其他非 PDF 输入只允许省略或传 `null`。使用 `-` 分隔，如 `1-10`、`1,3,5-7`、`r5-r1`。 |

OCR 策略和图片分析能力由 `tier` 与服务端实际引擎自动决定，客户端不能通过文件级参数单独关闭或开启。

### 输出格式

| 格式 | 产物类型 | 含义 | 需 API Key |
|------|----------|------|:--:|
| `markdown` | 文本 | Markdown 文本。 | 否 |
| `middle_json` | 文本 | 完整 Middle JSON，中间结构和高级调试。 | 否 |
| `structured_content` | 文本 | 面向 Agent 和新客户端的结构化内容 JSON。 | 否 |
| `layout_quality` | 文本 | 版面质量评分 JSON（fork 扩展，仅 Local Parse Server）。 | 否 |
| `layout_pdf` | 二进制 | 在原始 PDF 上绘制版面框的可视化 PDF（fork 扩展，仅 Local Parse Server，仅 PDF 输入）。 | 否 |
| `html` | 文本 | HTML 导出。 | 是 |
| `latex` | 文本 | LaTeX 导出。 | 是 |
| `docx` | 二进制 | Word 文档导出。 | 是 |
| `zip` | 二进制 | 自包含解析包；图片 sidecar 只通过 zip 返回。 | 否 |

所有产物都以 `purpose:"parse_output"` 的 File 对象存储。Job 响应只返回产物 File 引用；所有产物内容都通过 `GET /v1/files/{file_id}/content` 获取。

`images` 不是可请求的 `output_formats` 值。需要图片 sidecar 的客户端应请求 `zip`，并从 zip 包内读取 `middle_json` 引用的图片路径。

客户端应以 `GET /v1/health` 返回的 `features.output_formats` 作为当前部署实际支持格式。Local Parse Server 可以只暴露基础格式。

`json`、`content_list_v2` 不是 NEXT 版正式格式名，不进入公开格式集合。命名决策见 [ADR-0001](../decisions/0001-json-output-formats.md)。

### `layout_quality`（fork 扩展，仅 Local Parse Server）

对解析结果计算版面质量评分，产物为 `{文件名}.layout_quality.json`，
评分维度与 CLI 用法见 [layout_quality 使用文档](../../zh/usage/layout_quality.md)。

- 请求：`output_formats` 中加入 `"layout_quality"`。
- 响应：终态响应的 `output_files.layout_quality` 返回
  `{"file_id": "...", "bytes": ...}`，内容通过 Files API 下载。
- **评分失败不影响解析产物**：去噪后无有效正文页等评分异常只记录服务端告警，
  文件仍为 `completed`，仅 `output_files.layout_quality` 字段缺省。
  客户端应把该字段按可选字段处理。

### `layout_pdf`（fork 扩展，仅 Local Parse Server）

在**原始完整 PDF** 上按解析结果绘制版面框（block 边框 + 类型标签），
产物为 `{文件名}.layout.pdf`。用于人工核对版面识别质量。

- 请求：`output_formats` 中加入 `"layout_pdf"`。
- 仅 PDF 输入生效；非 PDF 文件不产出该字段。
- 使用 `page_range` 时只叠加选中页，未解析页原样保留。
- **绘制失败不影响解析产物**：只记录服务端告警，文件仍为 `completed`，
  仅 `output_files.layout_pdf` 字段缺省。客户端应把该字段按可选字段处理。

### `translate`（fork 扩展，仅 Local Parse Server）

请求翻译时，解析完成后将 `middle_json` 翻译为目标语言，文本类产物基于译文：

```json
{
  "files": [{"source": {"type": "file_id", "file_id": "file-01HXYZ123ABCDEF"}}],
  "tier": "standard",
  "output_formats": ["markdown", "middle_json", "layout_pdf"],
  "translate": {"lang_in": "en", "lang_out": "zh"}
}
```

- `translate.lang_in`：源语言提示，`"auto"` 自动检测（默认）。
- `translate.lang_out`：目标语言（默认 `"zh"`）。
- 连接参数（`base_url` / `model` / `api_key`）取自服务端 `translate` 配置，请求只覆盖源/目标语言。
- 产物语义：
  - `markdown` / `middle_json` / `structured_content` / `zip`：基于译文。
  - `layout_quality`：仍基于原始解析结果（版面质量反映原始版面）。
  - `layout_pdf`：输出**译文按原始版面渲染**的 PDF（`{文件名}.layout.pdf`），而非原始版面框叠加；未请求翻译时保持原始版面框叠加语义。
- **凭据缺失**：服务端 `translate` 配置缺少 `api_key`/`base_url`/`model` 时，`POST /v1/parse/jobs` 在建任务前返回 `400 invalid_request`（`param=translate`）。
- **翻译失败优雅降级**：单个单元翻译失败保留原文，不中断整本翻译；文件仍为 `completed`。

### 每页跑了哪条分支（fork 扩展）

请求 `middle_json` 时，`extensions` 逐页带着原始 PDF 侧的事实（契约见 [Middle JSON 信封](../middle-json/envelope.md)）：

```json
{
  "extensions": {
    "mineru": {"tier": "flash", "parse_mode": "txt"},
    "mineru_pdf_pages": {
      "version": 1,
      "pages": {
        "0": {"width_pt": 908.88, "height_pt": 1234.08, "rotation": 0, "text_layer_chars": 2830,
               "image_coverage": 0.0053, "raster_only": false, "source_page_idx": 0, "parse_mode": "txt"},
        "1": {"width_pt": 595.0, "height_pt": 842.0, "rotation": 0, "text_layer_chars": 0,
               "image_coverage": 1.0, "raster_only": true, "source_page_idx": 1, "parse_mode": "ocr"}
      }
    }
  }
}
```

`extensions` 里同时还有 `mineru_page_types`（页型）、`mineru_block_ids`（块溯源）与 `docvortex_layout`；
字段契约见 [Middle JSON 信封](../middle-json/envelope.md)。这些事实只随 `middle_json` 产物走：Tasks 面的
`output_formats` 只有 `default|docx|html|latex`（见 [health-models](health-models.md)），要逐页定分支请用 jobs 通道或 SDK。

- `mineru_pdf_pages.pages["<输出页索引>"].parse_mode` 是**这一页实际跑的分支**；文档级 `mineru.parse_mode`
  只是整本分类结果，混排文档下两者可以不一样。
- `text_layer_chars = 0`、`raster_only = true` 而 `parse_mode = "txt"` ——这页就是“扫描页跑了文字层分支”，
  输出为空不奇怪；`auto` 下不应该再出现这种组合。
- 抽页解析（`page_range`）时 `source_page_idx` 是原文件页号，与输出页索引不同。
- `text_layer_chars` 的数法**含字间空格**，跟产物里拼出的文本直接相除会低估召回十几个百分点；要算
  召回两侧都先去空白（[ADR-0042](../decisions/0042-per-page-parse-mode.md)）。

怀疑某几页质差时，**引擎内没有融合模式**（ADR-0042、backlog D-24），但闭环用现有字段就能完成：

1. 逐页算**归一化召回** = 去空白输出字符 / 去空白 `text_layer_chars`。
2. 低于阈值的页用 `files[].page_range` 单独投给更高 `tier`。
3. 逐页取更好的那份，并记下该页最终由哪个档位服务。

量下来的参考值：真实语料（18 本 / 166 页）文字层页召回**最低 91.1%、中位 ≥100%**，召回 <0.97 的页约 **4%**；
这些页重投 `standard` 约拿回 5%，其中大半是公式的 LaTeX 标记（剥掉标记约 +208 字/页）。扫描页没有文字层
可作客观参照，只能拿本文同档位的产出水平做相对比较。

### PDF 页级进度（fork 扩展，仅 Local Parse Server）

任务运行期间，`files[]` 中的 PDF 文件会携带 `progress` 字段报告页级进度：

```json
{
  "name": "report.pdf",
  "status": "queued",
  "progress": {
    "current_page": 64,
    "total_pages": 120,
    "stage": "inference"
  }
}
```

- `current_page`：0 基的下一个待处理页索引；`total_pages` 为本次解析的总页数。
- `stage`：`prepare`（页面渲染准备）、`inference`（模型推理）、
  `postprocess`（窗口内回填）、`done`（全部页面完成）。
- 进度按处理窗口（默认 64 页）推进，非逐页实时。
- 仅 PDF 输入产生该字段；文件进入 `completed`/`failed` 终态后 `progress` 为 `null`。
- 客户端应按可选字段处理，进度百分比可估算为 `current_page / total_pages`。

### 模型加载可见性（fork 扩展，仅 Local Parse Server）

按需加载模式下（未启用 `--preload-models`），`running` 状态的 job 响应可携带
`model_status` 字段，区分"模型加载中"与"解析中"：

```json
{
  "job_id": "job_01HXYZ123ABCDEF",
  "status": "running",
  "model_status": "loading"
}
```

- `"loading"`：进程内尚无就绪的模型运行时，当前任务正在触发按需加载；
  `"ready"`：模型已就绪，任务处于真实解析阶段。
- 非 `running` 状态该字段为 `null`；客户端应按可选字段处理。
- 服务端配置 `--model-idle-ttl`（缺省 300 秒）后，空闲超时卸载模型，下一个任务会重新
  出现一段 `loading` 阶段，属预期行为。

### 创建响应

创建成功时返回 `202`。客户端通过 `GET /v1/parse/jobs/{job_id}` 查询任务状态和结果。

```json
{
  "job_id": "job_01HXYZ123ABCDEF",
  "status": "queued",
  "queued_ahead": 0,
  "created_at": "2026-05-21T08:30:00Z",
  "tier": "standard",
  "output_formats": ["markdown", "middle_json", "structured_content", "zip"],
  "access_level": "registered",
  "files": [
    {
      "file_id": "file-01HXYZ123ABCDEF",
      "name": "report.pdf",
      "page_range": "1-12",
      "status": "queued"
    }
  ],
  "links": {
    "self": "/v1/parse/jobs/job_01HXYZ123ABCDEF",
    "cancel": "/v1/parse/jobs/job_01HXYZ123ABCDEF"
  }
}
```

创建响应字段:

| 字段 | 类型 | 说明 |
|------|------|------|
| `job_id` | string | Job ID。 |
| `status` | string | 当前 job 状态。 |
| `created_at` | string | ISO-8601 UTC。 |
| `tier` | string | 本次 job 的请求/解析 tier。请求省略或传 `null` 时，响应中返回解析后的 job tier；非 PDF/image 文件可能按 ADR-0024 在文件执行时归一为 `flash`，暂不暴露 file-level effective tier。 |
| `output_formats` | array | 实际接受的输出格式。 |
| `access_level` | string | `anonymous` 或 `registered`。 |
| `files[]` | array | 输入文件的队列状态。 |
| `links.self` | string | 查询任务 URL。 |
| `links.cancel` | string | 取消任务 URL。 |

### 终态响应

`GET /v1/parse/jobs/{job_id}` 查询到终态任务时返回 `200`。

```json
{
  "job_id": "job_01HXYZ123ABCDEF",
  "status": "completed",
  "created_at": "2026-05-21T08:30:00Z",
  "started_at": "2026-05-21T08:30:02Z",
  "finished_at": "2026-05-21T08:30:48Z",
  "tier": "standard",
  "output_formats": ["markdown", "middle_json", "zip"],
  "access_level": "registered",
  "progress": {
    "completed": 1,
    "failed": 0,
    "total": 1
  },
  "files": [
    {
      "file_id": "file-01HXYZ123ABCDEF",
      "name": "report.pdf",
      "page_range": "1-12",
      "status": "completed",
      "parse": {
        "model_used": "MinerU2.5-Pro-2605-1.2B",
        "duration_ms": 8234,
        "parser_version": "3.1.14"
      },
      "output_files": {
        "markdown": {
          "file_id": "file-01HXYZMD000001",
          "bytes": 51407
        },
        "middle_json": {
          "file_id": "file-01HXYZJSON000002",
          "bytes": 184320
        },
        "zip": {
          "file_id": "file-01HXYZZIP000004",
          "bytes": 286720
        }
      }
    }
  ]
}
```

文件结果字段:

| 字段 | 类型 | 说明 |
|------|------|------|
| `file_id` | string 或 null | 输入 File ID。`local` source 可以为 `null`。 |
| `name` | string | 文件显示名。 |
| `page_range` | string | 服务端规范化后的实际解析页码范围。请求未指定时为 `1-{total}`；请求指定时，服务端先按文件总页数展开倒数页码 `rN`，再去重并合并连续页码区间。例如 `1,2,3,r1,r1` 在 10 页文件中规范化为 `1-3,10`。 |
| `status` | string | 文件级状态。 |
| `parse.model_used` | string | 实际模型 ID。仅当该文件 `status="completed"` 时出现。 |
| `parse.duration_ms` | integer | 单文件从开始解析到结束的耗时，不包含排队时间。仅当该文件 `status="completed"` 时出现。 |
| `parse.parser_version` | string | 解析器版本。仅当该文件 `status="completed"` 时出现。 |
| `output_files` | object | 各输出格式对应的 File 引用。仅当该文件 `status="completed"` 时出现。 |
| `error` | object | 文件失败时出现，包含 `code` 和 `message`。仅当该文件 `status="failed"` 时出现。 |

`queued`、`running`、`canceled` 状态下的文件可以不返回 `parse`、`output_files` 和 `error`。`partial` job 中，成功文件按 `completed` 文件返回 `parse` 与 `output_files`，失败文件按 `failed` 文件返回 `error`。

## GET `/v1/parse/jobs/{job_id}`

查询任务状态和结果。终态 job 使用与终态响应相同的结构，但只返回产物 File 引用，不返回产物内容。未完成 job 可以只返回当前 `status`、`progress` 和 `files` 的阶段信息。

轮询建议:

- 初始间隔 2 秒。
- 使用指数退避。
- 最大间隔 30 秒。
- 进入终态后停止轮询。

错误:

| HTTP | code |
|------|------|
| 404 | `job_not_found` |

## GET `/v1/parse/jobs`

列出任务。anonymous 用户调用返回 `403 list_requires_api_key`。

查询参数:

| 参数 | 类型 | 默认 | 说明 |
|------|------|------|------|
| `status` | string | `null` | 按状态过滤，可逗号分隔。 |
| `limit` | integer | `20` | 返回数量，范围 `[1, 100]`。 |
| `after` | string | `null` | 游标，上一页响应的 `last_id`。 |
| `created_after` | string | `null` | ISO-8601 时间，只返回此时间之后创建的任务。 |
| `order` | string | `desc` | `asc` 或 `desc`。 |

响应:

```json
{
  "object": "list",
  "data": [
    {
      "job_id": "job_01HXYZ...",
      "status": "completed",
      "created_at": "2026-05-21T08:30:00Z",
      "file_count": 2
    }
  ],
  "first_id": "job_01HXYZAAA...",
  "last_id": "job_01HXYZBBB...",
  "has_more": true
}
```

错误:

| HTTP | code |
|------|------|
| 400 | `invalid_request` |
| 403 | `list_requires_api_key` |

## DELETE `/v1/parse/jobs/{job_id}`

取消未进入终态的任务。

```json
{
  "job_id": "job_01HXYZ...",
  "status": "canceled",
  "canceled_at": "2026-05-21T08:30:30Z"
}
```

错误:

| HTTP | code | 场景 |
|------|------|------|
| 404 | `job_not_found` | job 不存在或不属于当前租户。 |
| 409 | `job_already_terminal` | job 已完成、失败或已取消。 |

## 创建任务错误

`POST /v1/parse/jobs` 常见错误:

| HTTP | code | 场景 |
|------|------|------|
| 400 | `invalid_request` | 请求结构非法、source 缺字段、page_range 不合法等。 |
| 400 | `unsupported_output_format` | 输出格式不支持。 |
| 400 | `unsupported_source` | 当前部署不支持该 source 类型。 |
| 403 | `feature_requires_api_key` | anonymous 使用高级输出格式或 callback。 |
| 404 | `file_not_found` | `file_id` 不存在或不可见。 |
| 413 | `file_too_large` | 文件超过当前 access level 限制。 |
| 429 | `rate_limit_exceeded` | 触发 parse 类限流。 |
| 429 | `queue_full` | 待排作业已达准入上限（fork 本地 Server；`type` 仍为 `rate_limit_error`）。重试前先查 `GET /v1/parse/jobs`。 |
| 503 | `quality_tier_unavailable` | 请求的质量 tier 不可用，或 PDF/image 默认选择策略找不到可用的非 `flash` tier。 |

## 本地 Server 差异

Local Parse Server 的任务 API 与官方 API 保持同一结构，但有以下实现差异:

- 不支持 Webhook 时，`health.features.webhook` 必须为 `false`；收到 `callback` 时应返回 `400 invalid_request` 或明确忽略。
- `health.features.output_formats` 必须反映本地 server 实际支持的输出格式；当前本地实现支持 `markdown`、`middle_json`、`structured_content`、`layout_quality`、`layout_pdf` 和 `zip`。
- **Job 持久化（fork 扩展）**：`--job-db-path` 指定 SQLite 文件路径后，parse job 记录持久化到该文件；默认空值表示不持久化（纯内存，重启后任务列表为空）。重启后历史任务从 SQLite 恢复，其中重启前处于 `queued`/`running` 的任务无法继续执行，会被标记为 `failed`（并补 `finished_at`）以便客户端感知；`completed`/`partial`/`failed`/`canceled` 等终态任务原样恢复（状态、进度与 `output_files` 引用保留）。
  注意：Files API 的文件元数据是内存态，**重启后已恢复任务的产物 `file_id` 无法再下载**（返回 `404 file_not_found`）。需要保留产物的客户端应在重启前下载，或重启后重新提交任务。
- `health.features.sources` 必须反映本地 server 实际允许的 source 类型；只有启动时开启 `--allow-local-source` 才包含 `local`。
- `local` source 可以不生成输入 `file_id`；响应中应保留 `name` 和文件级状态。
- 对 PDF/image，省略 `tier` 或传 `null` 时，只能按默认选择策略选择本地可发现的非 `flash` 质量 tier，不能回退到 `flash`；如果只有 `flash` 可用，应返回 `quality_tier_unavailable`。
- 对 OFD/EPUB/Office/HTML/CSV/TSV，API Server job 按批量规则处理，即使 job tier 是质量 tier，文件实际解析也按 `flash` 语义归一；其它 text 不进入 parse job；暂不新增 file-level effective tier 字段。
