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
| D-13 | D1 收口：api-server 采用 Tasks 内核、jobs 作为长期只读投影（含能力公告选路与页级进度上收到 TaskStore）、Router 契约对齐 | 方案见 ADR-0041（D1-a 已定：jobs 轮询长期保留；D1-b：与 D-14 分开；D1-c：monitor 路由已抽出 `mineru/parser/monitor_routes.py`）；验收是逐个删除 `tests/unittest/conftest.py` 里 D1 的 skip／ignore 条目并全绿，外加 jobs↔tasks 进度一致性测试；P0 契约基线已完成（`tests/unittest/test_api_jobs_contract_snapshot.py` + ADR-0041 的差异表）；P1 接缝已定位（唯一断点是 `task_backend` → `api_server.ExecutionStore`，6 个符号，见 `tests/unittest/test_tasks_kernel_seam.py`），切片 1 已在分支 `d1-p1-tasks-kernel` 做过一轮实验（内核 609 行进树、import 打通，但 FileStore 还缺 13 个方法，不可运行，未进 master）；清单与落地结果见 ADR-0041。**P1 已翻转完成**（F1：jobs 路由切到 Tasks 内核，`JobStore`／`_run_job` 退役，跨重启记录＋429 准入＋`queued_ahead` 由 `mineru/tasks/journal.py` 保住，分支 `d1-p1-tasks-kernel` 全量 4234 passed）；下一步 P2（Router 把 jobs 建任务翻译成 `POST /v1/tasks`，客户端 `--remote-url` 复活）与 P3（`/v1/health.features`、`/v1/tiers` 补分档能力字段） |
| D-14 | D2 收口：doclib 切到 `parse_queue_svc` + `parse_execution_svc`，`mineru/queue` 退化为可选后端 | **已收口**（切片 S1／S2／S3，逐切片记录见 `upstream-behavior-review.md` 的 D-14 一节）。S1：doclib 入口一通（config／日志／每应用一个 `ParseServerHealth`／入库·队列·执行平级组装／退出先停后台任务），修掉 `create_app()`／`main()` 的 NameError，原本整组延后的 8 个 doclib 模块解禁后 78 passed。S2：删除被 4.1.7 同步带回来的 legacy 复合服务 `doclib/services/parse_svc.py`（不保留委托壳），`mineru/doclib` 对 `mineru.queue` 的引用归零并加静态门禁。S3：服务侧对 `mineru.queue` 的引用收进 `mineru/tasks/journal.py` 一条缝（`api_server` 与 `kit api-server` 改从 journal 取 `QueueFullError` 与 `default_job_db_path()`），消费者清单由 `test_tasks_architecture.py` 静态看住；`claim`／`WorkerPool` 核实为无生产调用方，作为批处理接入点保留。同步提示：下次上游同步会在 `parse_svc.py` 遇到 delete/modify，默认保持删除且不重新接线。遗留的产品决策不在本轮：D-17、D-18 |
| D-15 | D3 收口：webui／gradio 采用上游 `mineru.cli.gradio_app` 结构，并复核 gradio JS 的 observer 自观察是否真在浏览器里循环 | 待设计；保留平台标记的 `mlx-vlm`（ADR-0038）；验收删 `test_kit_gradio*` 条目 |
| D-16 | DocVortex 发版后的补丁维护：rebase `block_id` 到新 tag、复核 epub 指纹剔除、抬 git pin | 流程见 ADR-0039 D6；每次先跑 `scripts/ci/check_docvortex_patch.py`（pin 与两处锚点的机器体检），再跑 DocVortex 套件（基线 7801 passed）、MinerU 套件 |
| D-17 | doclib 解析队列的待排上限与提交点准入 | 待决策；原由复合服务经共享队列 `max_pending=100` 提供（满则行 `failed(queue_full)` 并报错），D-14 换成 `parses` 表排队后不存在了，上游也没这条能力。先决定要不要收回来（上限按什么口径：待排行数还是未覆盖页数），再考虑错误码与状态码；不要为了它把共享队列接回去 |
| D-18 | jobs 侧是否需要一个不依赖共享队列的模式（journal 后端可替换） | 待决策；D-14 S3 把引用面收进了 `mineru/tasks/journal.py`，但没逆着 ADR-0041 D1-d（「复用 `QueueStore`，不新增存储实现」）加后端抽象。**已排除的那半个问题**：「不依赖队列」听着像只要抽象后端，实际先要回答重启后 pending 归谁——那条已经在 journal.recover() 扫非终态行时定下来了（标中断、不续跑，见 `upstream-behavior-review.md`）。剩下的真正问题只有存储抽象：先定抽象边界（journal 接口？只做内存模式？）以及愿意丢掉跨重启记录／准入／`queued_ahead` 哪几项；不要先抽接口再补需求 |

## 证据与历史背景

- [结构优化验收](https://github.com/opendatalab/MinerU/blob/master/docs/archive/reviews/architecture-optimization-status.md)
- [Doclib 错误评审](https://github.com/opendatalab/MinerU/blob/master/docs/archive/design/doclib-error-handling-gap-review.md)
- [EveryDoc 差异评审](https://github.com/opendatalab/MinerU/blob/master/docs/archive/design/everydoc-doclib-gap-review.md)
- [原开放问题](https://github.com/opendatalab/MinerU/blob/master/docs/archive/design/open-questions.md)
- [原实现计划](https://github.com/opendatalab/MinerU/blob/master/docs/archive/design/implementation-plan.md)
- [历史性能报告及原始数据](https://github.com/opendatalab/MinerU/tree/master/docs/archive/performance)

新工作在此登记目标和验证边界；形成决定后更新相应规范或 ADR，再从本表移除。旧实验失败、环境限制和未实现提案不追溯抹去。
