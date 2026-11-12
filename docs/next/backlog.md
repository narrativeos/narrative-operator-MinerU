# 当前待办与待决问题

本页是后续工作的唯一索引，不授权自动执行历史计划。整理基于 4.1.2；标为“待复核”的项目来自旧评审，
领取前必须用当前调用链和回归验证仍然存在，不把旧报告的“未处理”直接当作当前缺陷。

## 已收敛，不再重复排期

- 上游已收敛为 Tasks 是唯一异步解析接口，公共协议位于双语用户文档；fork 本轮按 ADR-0039 D1
  延后采用（jobs 面保留），收口方案见 ADR-0041，因此不得把上游该收敛当成 fork 现状。
- API 共享模型已集中在 `mineru/tasks/contracts.py`，Doclib 解析职责已拆分为入库、队列、执行、
  读取服务；其中 Tasks 内核与 doclib 队列拆分明细在 fork 内尚未接线（ADR-0039 D1／D2）。
- Middle JSON 采用 DocVortex schema 2.0；历史兼容仅限 Doclib 缓存。旧 HTTP 3.x 兼容计划已结束。
- `mineru-kit version`、四档名称、页码规范和服务启动上限已有实现，不再按早期计划重做。
- 结构优化 PR #5665 的完成记录已归档。

## 待办

| ID | 范围与下一步 | 状态／验收入口 |
|---|---|---|
| D-01 | 嵌入式宿主的自定义公式分隔符：核对初次 FTS 写入与重建索引是否使用同一宿主配置 | 待复核；源自结构优化记录的非阻断后续项；比较真实 DB 中两条路径的文本 |
| D-02 | Doclib ingest 失败后的显式重试、错误阶段及时间元数据 | 待设计；合并旧 E-003/E-004 与 G-004；保持 scan 刷新语义，不引入无界自动重试 |
| D-03 | Doclib 解析后索引／元数据持久化失败、服务重启中断的错误分类 | 待复核；旧 E-005/E-007；检查 parse_execution_svc、parse_errors、app startup 及失败恢复测试 |
| D-04 | failed parse 的显式重试语义与历史成功缓存保护 | 待设计；旧 E-006；先决定新建批次或重置批次，不能覆盖已完成产物 |
| D-05 | compaction 的数据库替换事务与磁盘产物的一致性 | 待复核；旧 E-008；检查当前事务与进程中断恢复，而非重新实现已有 JSON-first 写入 |
| D-06 | watch 失败的结构化状态、scan/refresh 日志与内部扫描重试策略 | 待设计；旧 E-009/E-011、G-006；区分人工 scan 与后台 watch |
| D-07 | CLI/Doclib 错误的 HTTP 状态、诊断信息和可操作扩展 | 待设计；旧 E-012/E-013、OQ-B-004/OQ-S-015；与公共 Tasks 及 file-parse 协议分开 |
| D-08 | Doclib 作为第三方 SDK/API 的稳定性等级、服务发现命名空间及便利接口 | 待决策；旧 OQ-C-012/C-013、OQ-S 系列；不恢复已经删除的别名或旧参数 |
| D-09 | 搜索结果可信度、更细粒度引用与解析版本追踪 | 待设计；旧 G-008/G-009/G-010；先复核现有 locator、metadata 和缓存能力 |
| D-10 | 公共 JSON Schema 发布方式及新增文档字段／结构化输出提案 | 待决策；共享 schema 变更归 DocVortex，MinerU 产品扩展归宿主；不把旧草案当成现行协议 |
| D-11 | 质量评测语料、性能基线、可靠性指标、语言覆盖与公开路线图 | 待确定范围；旧 OQ-R 系列；历史性能结果只能证明其记录的版本和设备 |
| D-12 | 第三方插件的本地 4.1 Tasks 集成验收及可导入工作流 | 待上游兼容证据；分别记录插件版本、云／本地模式和真实调用结果，不从旧截图推断兼容 |
| D-13 | D1 收口：api-server 采用 Tasks 内核、jobs 作为长期只读投影（含能力公告选路与页级进度上收到 TaskStore）、Router 契约对齐 | 方案见 ADR-0041（D1-a 已定：jobs 轮询长期保留；D1-b：与 D-14 分开；D1-c：monitor 路由已抽出 `mineru/parser/monitor_routes.py`）；验收是逐个删除 `tests/unittest/conftest.py` 里 D1 的 skip／ignore 条目并全绿，外加 jobs↔tasks 进度一致性测试；P0 契约基线已完成（`tests/unittest/test_api_jobs_contract_snapshot.py` + ADR-0041 的差异表）；P1 接缝已定位（唯一断点是 `task_backend` → `api_server.ExecutionStore`，6 个符号，见 `tests/unittest/test_tasks_kernel_seam.py`），切片 1 已在分支 `d1-p1-tasks-kernel` 做过一轮实验（内核 609 行进树、import 打通，但 FileStore 还缺 13 个方法，不可运行，未进 master）；清单与落地结果见 ADR-0041。**P1 已翻转完成**（F1：jobs 路由切到 Tasks 内核，`JobStore`／`_run_job` 退役，跨重启记录＋429 准入＋`queued_ahead` 由 `mineru/tasks/journal.py` 保住，分支 `d1-p1-tasks-kernel` 全量 4234 passed）；**P3 已落地**（2026-07-29，按真上游 `fe086b3a`）：`auto` 且未声明 `tiers` 时走 `resolve_server_tiers()` 做本进程一次启动校准（显式上限／显式集合仍不跑）；`_preload_local_models()` 不再收 `language`，`_preload_server_models(tier, *, vlm_config=None)` 与上游同形——顺带修掉一个 fork-only bug：旧代码拿 `--language` 预热表格模型，而 `hybrid.py` 运行时的缓存键写死 `lang="ch"`，`--language en` 时暖的是运行时永远不会要的变体；依赖预检与预加载改看实际开放档位（`model_tier_for_server_tiers`，发布为 `state.model_tier`），`create_app(tiers=("flash",))` 不再预检 VLM / 预加载 Hybrid；补上 `state.server_tiers`。卡住的六个模块（`test_task_tiers`／`test_native_server_contract`／`test_parser_api_status`／`test_tier_recommendation`／`test_vlm_remote`／`test_parser_api_ocr`）解跳全绿，三个文件的文件内 D1 skip 标记同时删除；全量 **4835 passed / 571 skipped**，门禁基线从 322 passing 改写为 237 passing（**失败位置不变**，少的 85 条是两个已解跳模块改由正常套件跑）。仍红的三个已实测定位并留在跳过表：`test_hardware_info` 7 条（`hardware --help` 把 fastapi／mineru.parser 拖进来，入口惰性缺失）、`test_hardware_recommendation` 1 条（`standard` 上限含 `advanced` 的 ADR-0024 立场，上游不含）、`test_server_tiers` 16 红且单跑会挂在真实 ONNX 设备选型上（启用前需隔离 fixture）。**默认启动语义改了**：不写 `--tier` 就会做启动校准，弱机器上开放档位可能比旧版低——不认可就在服务单元写 `--tier`。详见 `docs/next/upstream-behavior-review.md` 的「P3 落地」。**下一步只剩 P4**（ADR-0039 的 D1／D4 收尾与版本号）；**P4 也已落地**（2026-07-29）：ADR-0039 的 D1／D4 标为已关闭
（D1 保留立场不变但实现已换为只读投影；D4 随 P2 关闭，能力公告按实现写回
`features.parse_sources`，不是当时预想的 `features.async_api`）；双语 `usage/http_api.md` 补「异步表面：
Tasks 与 jobs 对照」（全是实测：`job_id` 就是 `task_id`、列表只覆盖进行中记录、429／`queued_ahead`／
跨重启记录只在 jobs 面）；`LOCAL_START.md` 与 `mineru-kit.md` 的 router 段落 grep 过了，两边都没有
「对接 fork api-server 不可用」的断言，无需改动；版本号核对：上游 `master` 仍是 `4.1.7`，基线不变，
双语 changelog 补上 `4.1.7+narrative` 条目（之前元数据里有号、发布历史里只有 `## 4.1.7`）。
**D-13 至此收口**；仍延后的测试面只剩 `test_server_tiers`／`test_hardware_info`／
`test_hardware_recommendation`（原因实测写在 `tests/unittest/conftest.py`）与 `test_api_model_ownership`
的一条文件内 skip（D2 的 native 会话归属） |
| D-14 | D2 收口：doclib 切到 `parse_queue_svc` + `parse_execution_svc`，`mineru/queue` 退化为可选后端 | **已收口**（切片 S1／S2／S3，逐切片记录见 `upstream-behavior-review.md` 的 D-14 一节）。S1：doclib 入口一通（config／日志／每应用一个 `ParseServerHealth`／入库·队列·执行平级组装／退出先停后台任务），修掉 `create_app()`／`main()` 的 NameError，原本整组延后的 8 个 doclib 模块解禁后 78 passed。S2：删除 legacy 复合服务 `doclib/services/parse_svc.py`（不保留委托壳）。**归因更正**：真上游树里从来没有这个文件，它是 fork 拆分队列与执行时留下的旧实现，在一次 fork 侧合并里活了下来；删掉它删的是 fork 自有死代码，不是上游文件。`mineru/doclib` 对 `mineru.queue` 的引用归零并加静态门禁。S3：服务侧对 `mineru.queue` 的引用收进 `mineru/tasks/journal.py` 一条缝（`api_server` 与 `kit api-server` 改从 journal 取 `QueueFullError` 与 `default_job_db_path()`），消费者清单由 `test_tasks_architecture.py` 静态看住；`claim`／`WorkerPool` 核实为无生产调用方，作为批处理接入点保留。同步提示：该路径上游不存在，因此不会有 delete/modify；要盯的是上游 `parse_queue_svc.py` / `parse_execution_svc.py` 的行为变动。遗留的产品决策不在本轮：D-17、D-18（两条的「上游怎样」已按真上游更正） |
| D-15 | D3 收口：webui／gradio 采用上游 `mineru.cli.gradio_app` 结构，并复核 gradio JS 的 observer 自观察是否真在浏览器里循环 | 待设计；保留平台标记的 `mlx-vlm`（ADR-0038）；验收删 `test_kit_gradio*` 条目 |
| D-16 | DocVortex 跟上上游 | **已完成（2026-11-10），并改为 merge 模型**。上游 `myhloli/DocVortex` 默认分支 `main`（0.6.16–0.6.21 连发）。fork 的 `main` 用两次 merge 跟上：`Merge upstream/main`（只冲突 `version.py`，取上游）+ `Merge sync/v0.6.21-block-id`（补全补丁的 epub 指纹剔除与 block_id 测试，add/add 冲突取新版）→ `cb384b55`，**与 cherry-pick 分支树逐字节一致**；已普通 fast-forward 推送，**没有 force-push**。MinerU pin 跟 fork `main`。跟随 3 处上游变更：①视觉素材裁剪对退化几何改成抛错 → 新增 `mineru/backend/analysis/pdf/visual_crops.py`，整批失败摘出退化块再裁、原位放回，**内容保留、只是不配图**；②跨页单元格接行不再占位空首格 → 测试期望 `["Y"]`；③装了 onnxruntime-ep-webgpu 后校准多一次探测子进程 → 测试定位带请求 JSON 的那次调用。套件 **4910 passed / 571 skipped / 0 failed**，补丁自测 6 passed，体检通过，服务重启后 router Tasks 端到端 completed。**下次同步**：`git merge upstream/main` → 抬 pin → 体检 + 两侧套件 |
| D-17 | doclib 解析队列的待排上限与提交点准入 | **已定：不做**，只剩一个重开条件。**归因更正**：这条上限从来不是上游能力——真上游没有 `mineru/queue`，它的 `parse_queue_svc` 对 `parses` 表排队也没有 `max_pending`／`pending_count`。它是 **fork 自己 P3 队列轮**把 `parses` 行镜像进共享队列时的副产品（满则行 `failed(queue_full)`），而那个镜像正是 D-14 S2 删掉的 fork 自有实现。所以删掉它**是回到上游语义，不是偏离上游**。无上限的真实后果只有两条：待排行数无上界（磁盘与列表长度问题，不是稳定性问题，worker 在持续消费）与客户端拿不到背压信号；本轮只在行为文档里写清「提交点不拒绝、过载表现为排队变长」。**重开条件**：doclib 对外提供多租户 HTTP 面。届时四件事一起定，不要先加一个 `max_pending` 配置项（那是把 fork 旧镜像路径那个 500 的副作用重演一遍）：口径 = `parses` 待排行数、状态码 = 429、错误码不复用旧 `queue_full` 语义、落点在 `request_parse` 提交点且不引入第二个存储 |
| D-18 | jobs 侧是否需要一个不依赖共享队列的模式（journal 后端可替换） | **已定：不做后端抽象**，只剩一个重开条件。**归因更正**：`mineru/queue` 是 **fork 独有模块**（真上游 `fe086b3a` 树里没这个目录，引入提交 `fbcc5257`），上游也没有 jobs 面（真上游 api_server 里 `parse/jobs` 出现 0 次，只挂 `build_task_router`）。所以「jobs 依赖队列」整套是 fork 自有形状，不是对上游行为的偏离；「抽象后端」这个说法也不成立——所谓无队列模式在上游视角下就是**退役 fork 独有的 queue 与 journal**，不是给上游模块加接口。保留它们的理由仍成立（jobs 面长期保留＝D1-a，要跨重启记录、429 与 `queued_ahead`），但要说清这三项是 fork 用 `mineru/queue` 换来的，不是上游给的。收益侧：它是 640 行、零第三方依赖、**一个引用点加一条静态门禁**的 leaf（D-14 S3），抽象层本身却是新的 fork 独有代码。真做成「无队列模式」就是 ADR-0041 的选项 A（丢跨重启记录、丢 429、丢 `queued_ahead`），那是产品退化不是架构改进，而选 C 的前提没变。最后一个真问题（重启后 pending 归谁）已用状态机关掉：`journal.recover()` 扫非终态行。**重开条件**：`queue.db` 成为运维事实（WAL 争用、锁超时误伤、保留期回收不够），或要把 journal 换成别的 durable store；先写 ADR，不要先抽接口 |
| D-19 | jobs 详情里跨重启记录的中断原因在 HTTP 上不可见 | **已修（2026-11-10）**。不引入作业级 `error`：镜像详情按载荷里的 `file_names`（无名单则按 `file_count`）合成逐文件条目，把 `server_restarted` 挂在既有的 `files[].error` 上——**错误位置与 live 记录一致，两个表面形状不分叉**。镜像记录没有可下载产物，因此 `file_id` 为 `null`，`output_files` / `parse` 为 `null`。钉在 `tests/unittest/test_jobs_projection.py`（含「镜像详情键集必须等于 live 投影键集」这条不变量）。契约文字见 `docs/next/api/parse-jobs.md`。 |
| D-20 | 大幅面页面是否需要分块(det tile)检测 | 整页拍平送检时字高 ≈ 字号 × 960 ÷ 页面长边(pt)：A4 上 10.5pt 约 12px，1772x3347pt 上只剩约 3px，det 只得标题（实测：渲染 75dpi 与 200dpi 都一样，说明提高 dpi 或放开 DocVortex 的渲染长边上限都不解决问题）。同一页按块裁切识别时不受影响，实测 46 行正文全部识出，所以先要回答的是**哪类页面走拍平、哪类走按块**（`mineru/backend/analysis/pdf/window.py` 与 `text/` 下的分支），再决定要不要给拍平路径加分块 det：把大页切成若干带重叠的 tile 分别检测再合并坐标。代价是 det 推理次数按 tile 数线性增长，且要处理跨 tile 的框合并；先量清楚命中率再动手，不要按“大图=必然丢字”的直觉改。 | **实测更正**：det 框数量少不等于正文丢——同一内容在 3,347pt 大幅面页与 842pt A4 页上识别量一致（3,228 vs 3,207，参照 3,232），丢的是框的粒度与阅读顺序，不是文字。 |
| D-21 | 混合文档已修，VLM 档文字层还原仍偏低（**口径与 DocVortex 0.6.21 均已验证**） | 45 页年鉴子集，`scripts/probe_recall_v2.py`（产物侧=拼接全部 span 文本；还原率=文字层字符的多重集交集占比，与顺序无关）。**有文字层的页**：flash **99.9%**、basic **75.5%**、standard **53.0%**；顺序相关口径分别是 54.4% / 72.6% / 51.0%（该列把排序差异也算成缺失，不能当丢失看）。**位图页**三档产出相当（14,670 / 14,670 / 14,891 字），空页 0。耗时 19.8s / 12.1s / 50.8s。**结论**：VLM 档是在重新识别文字而不是使用文字层，因此按页选分支不等于会用文字层；**要文本保真就 flash + auto**，standard 只用于公式/表格/结构还原。旧表里的 94%/52% 来自那把坏尺子，已作废。若要让 medium+ 在文字层页也优先用文字层，需要新 ADR（会改变 VLM 档语义）。**数字已在 DocVortex 0.6.21（当前 pin，`cb384b55`）复测：逐位相同**（5054 / 6748 / 4736 字，99.9% / 75.5% / 53.0%），即 0.6.16–0.6.21 没动文字层还原路径。剩下的是政策决定，不是测量问题。 | D-24 | 融合模式（auto 之外，逐页或全本用第二个引擎取更好的一份） | **已探完，引擎内不做；闭环交给调用方**。`scripts/probe_fusion_pages.py --escalate` 在真实语料（18 本 / 166 页：论文、财报、期刊、521 页年鉴抽 30 页、1,800pt 大幅面扫描）上量到：**文字层页召回最低 91.1%、中位 ≥100%**，位图页产出中位 380 字；默认阈值触发 8 页只找回 37 字（+0.01%）。把文字层召回阈值收到 0.97，触发 6/136 页且**6 页全部有收益**（每页多花 5.2s），表面 +2,743 字——但**剥掉 LaTeX 标记后真实收益只有约 +208 字/页**（demo2 p3：文字层 4,580、flash 4,285、standard 原文 5,163、去标记 4,493），即触发页上约 +5%，语料级约 +0.3%；同时 standard 会丢 flash 有的约 130 字，所以是**换**不是加。**不做引擎内融合模式的理由**：收益集中且稀薄，而闭环已经存在——调用方拿 `extensions.mineru_pdf_pages` 的逐页事实 + 现有 `page_range` + 更高 `tier` 就能只重投可疑页，引擎不必长出一个新模式 | （**待重测**：页级字数用同一把坏尺子，上界与触发率需按 span 拼接口径重算）
| D-25 | 年鉴 11–30 页「standard 丢字块」 | **结案：度量假象，没有文本丢失**。之前所有「丢 420 字」都来自**把原始字符串拿去 JSON dump 里做子串匹配**——产物会把一段文字拆成多个 span（`"山东年鉴2019"+"SHANDONG"+"YEAR"+"BOOK"`、图注按 ▲▶①②③ 拆分），子串必然匹配不上。正确口径是**先把页内所有 span 文本拼起来**再比，并对残差做8 字滑窗判断「仅分段/顺序差异」还是「真缺」。用该口径重测 11–30 页：**high 真缺 0 字、flash 真缺 0 字**。p19 那 6 张图片的说明文字在产物与 markdown 里都在。fork 与 upstream「逐字一致」也是同一假象的特征，不是证据。**连带需要重做**：D-20/D-21/D-24 里用同一把坏尺子（对产物块做形状猜测式抽取）测出的召回与上界数字。
| D-26 | 上游测试的进程级隔离缺失：同一批测试**单文件跑绿、完整套件 `-n 8` 跑红** | 2026-11-12 用 HEAD 与改动后各跑一遍完整套件、按测试身份对照实测：`test_api_server_logging` 21 红、`test_resource_retention` 8、`test_parse_result_assets` 4、`test_pdf_page_id` 3、`test_api_offline_docs` 2、`test_hardware_recommendation` 1（同一批在单文件复核里 0 红）。它们读的是进程级一次性状态——loguru 与配置快照、静态资源与代理路径装配、设备与推荐缓存、资源保留计时，并行套件里邻居测试会先改到。**下一步**：给这些模块加显式隔离 fixture（每测试重置快照），验收是它们从 `tests/unittest/conftest.py` 的跳过表消失且在完整套件里绿。在那之前不要用「单文件绿」作为解跳依据——本轮就是这么错过一次 |
| D-27 | WebUI 转换服务不认识 api-server 的 URL 源：`ValueError: Unknown source type: api_server._UrlSource` | 待设计；由 D-26 同轮的完整套件对照暴露（`test_url_source_security.py` 14 条）。上游把 URL 源当一等公民，fork 的 `mineru/kit/gradio/conversion_service.py` 只分发本地路径／字节，遇到 api_server 侧的 URL 源直接抛。属 D-15 的实质代价之一，不是测试写错。**下一步**：先决定 WebUI 是否允许直接提交 URL 源（涉及 SSRF 与 `allow_local_source` 语义，见 `test_url_source_security.py`），再补分发分支；不要在转换服务里加宽 `Any` 兜底 |
| D-28 | `mineru-kit webui` 的真实启动路径是坏的：`launch_webui` 向 `launch_gradio` 转发三个它不接受的关键字 | **实测确认（2026-11-12）**，不是推断。`mineru/kit/gradio/app.py:1351` 的 `launch_gradio` 签名里只有 `tier: ServerStartupTier = "auto"`，**没有** `api_server_tier`／`api_server_language`／`latex_delimiters_type`；而 `mineru/kit/commands/webui.py:95-115` 三个都照原样转发，真实调用必然 `TypeError`。测试看不见它，因为 `test_kit_gradio` 用 `monkeypatch.setattr(gradio_app, "launch_gradio", Mock())`。AST 静态核对脚本（一次性，未入库）输出：`TypeError on real path: ['api_server_language', 'api_server_tier', 'latex_delimiters_type']`。**连带的面差异**：命令门面把选项声明成 `"--api-server-tier", "--tier"` 两个别名并按 `SERVER_TIERS` 校验，于是 `--tier auto` 被拒（`Unsupported API server tier 'auto'.`）；而 `mineru/types.py:124` 已定义 `SERVER_STARTUP_TIERS = ("auto", *SERVER_TIERS)`，`launch_gradio` 的默认也是 `auto`。上游测试要求帮助里出现 `--tier`、**不出现** `--api-server-tier`，且 `launch_gradio` 收到的 kwarg 是 `tier` 而非 `api_server_tier`。**下一步**：先决定 `--api-server-language`／`--latex-delimiters-type` 这两个 CLI 选项的去留（`launch_gradio` 侧没有对应参数，删是公共 CLI 删除），再改校验到 `SERVER_STARTUP_TIERS`、默认 `auto`、按 `tier=` 转发。验收是 `test_kit_gradio` 从 `tests/unittest/conftest.py` 的跳过表消失且在完整套件里绿 |

## 证据与历史背景

- [结构优化验收](https://github.com/opendatalab/MinerU/blob/master/docs/archive/reviews/architecture-optimization-status.md)
- [Doclib 错误评审](https://github.com/opendatalab/MinerU/blob/master/docs/archive/design/doclib-error-handling-gap-review.md)
- [EveryDoc 差异评审](https://github.com/opendatalab/MinerU/blob/master/docs/archive/design/everydoc-doclib-gap-review.md)
- [原开放问题](https://github.com/opendatalab/MinerU/blob/master/docs/archive/design/open-questions.md)
- [原实现计划](https://github.com/opendatalab/MinerU/blob/master/docs/archive/design/implementation-plan.md)
- [历史性能报告及原始数据](https://github.com/opendatalab/MinerU/tree/master/docs/archive/performance)

新工作在此登记目标和验证边界；形成决定后更新相应规范或 ADR，再从本表移除。旧实验失败、环境限制和未实现提案不追溯抹去。
