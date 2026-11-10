# ADR-0043: Doclib 不暴露引擎执行选项

- 状态: Accepted（决定：**不做**）
- 日期: 2026-11-10
- 关联: [ADR-0020](./0020-doclib-schema-stability.md)、[ADR-0042](./0042-per-page-parse-mode.md)、[ADR-0041](./0041-tasks-jobs-coexistence.md)、[backlog D-21](../backlog.md)

写这份 ADR 的直接原因是同一个事实被记错两次：一次把内部名 `parse_mode` 当成公开参数，断言「fork 的
HTTP 面没有 `ocr_mode`」（错，Tasks 与 jobs 都有）；一次把 doclib 没有该字段写成「通道漏接」（错，
那是契约选择）。核清之后把决定钉在这里。

## 事实

按签名与模型字段核过的通道现状：`mineru.parser.parse` / `parse_async`、`MinerUParser`、
`MinerUApiParser`、`mineru-kit parse --ocr-mode`、`POST /v1/tasks`、jobs 任务请求体、gradio 的强制
OCR 复选框都有 `ocr_mode`；**只有 doclib 没有**。

doclib 的解析提交契约是 `ParseRequest{path, tier, page_range, force, remote}`——**没有任何引擎执行
选项**，连 `image_analysis` 也不在其中。它的解析身份是 `(sha256, tier, page_range)`，
`parse_queue_svc`、`content_read_svc`、`compaction`、`ingest_svc` 都按这个身份判定缓存命中与产物可读。
执行侧只传 `api_url` / `api_key` / `tier` / `include_images`，其余按服务端默认，也就是 `auto`。

## 决策

**doclib 契约保持不变**，不增加 `ocr_mode`（也不增加其他引擎旋钮）。三条理由：

1. **身份里没有执行选项，正是 doclib 的一致性来源**。缓存命中的语义是「产物可比」。把 `ocr_mode`
   放进身份，要么让 `auto` 与 `ocr` 在结果相同时也各存一份产物，要么——如果只当执行参数用——
   出现「换了 `ocr_mode` 仍命中旧产物」的静默错结果。前者是存储翻倍，后者是错结果，都比少一个旋钮差。
2. **质量诉求已经在默认路径上被满足**。doclib 走服务端 `auto`：`flash` 会按页选分支（ADR-0042），
   非 flash 档位的 VLM 路径本来就能读扫描页（实测一页整页位图在 `standard` 下输出 3,206 字）。
   也就是说「扫描段整段丢字」这个原始问题在 doclib 里不需要新参数就已解决。
3. **真要暴露旋钮时，正确的形状不是加一个字段**，而是让身份携带一份规范化的 options 分量：新增列、
   迁移、`content_read_svc` 与 `compaction` 的选取逻辑一起改，并决定产物去重与清理策略。那需要它
   自己的 ADR，不能搭在某次「顺手补个字段」上。

## 影响

- doclib 里无法强制 `txt`（想省时间）或强制 `ocr`（想换检测形态）。需要显式控制的场景走 Tasks/jobs
  HTTP 面，或 SDK。这条限制在 `docs/next/pitfalls.md` 与通道一致性用例里可见。
- 默认质量不因缺少该参数而受损；受损的是「想覆盖默认」的能力，这是明确放弃的部分。

## 门

`tests/unittest/test_channel_parity_ocr_mode.py` 里两条：

- doclib 的执行路径不得出现 `ocr_mode=`——防止悄悄传参数而不改身份。
- `ParseRequest` 的字段集合钉死在 `{path, tier, page_range, force, remote}`——加字段必须同时改解析
  身份并更新本 ADR。

其余通道的词表与默认值由同一个文件校验（取值只在 `mineru.types.OCR_MODES` 定义一份）。
