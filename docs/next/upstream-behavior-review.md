# fork 与上游 4.1.7 的行为差异审查

> **比对基准的更正（先读这一条）**：本页早先的所有版本把 `sync/upstream-4.1.7` 当上游用，那是
> 错的——它的顶点 `21d6eea0` 是 **fork 侧提交**（父提交 `00b9b594` 也是 fork 的，祖先里才包含
> 上游 `fe086b3a`），内容是「合并上游 4.1.7 ＋按 ADR-0039 保留 fork 立场」的产物。用它做基准，
> 量出来的是「fork 在同步之后自己改了什么」，不是「fork 与上游差什么」。
>
> 真上游基准：`upstream/master`（当前 `8cd08422`），4.1.7 的发布提交是 `fe086b3a`。
> 两个口径的差别是量级上的：`mineru/` 下 **vs 真上游：新增 38 / 改动 49 / 删除 0**；
> vs 那条 fork 侧合并分支：新增 11 / 改动 22 / 删除 1。
>
> 因此本文件早先某些「上游也如此」的归类需要重读；已核实的错判列在下面「错判修正」一节。

对照上游 `fe086b3a`（`chore(release): prepare MinerU 4.1.7`）逐文件比对，只回答一个问题：
**fork 相对上游，是加东西，还是改了上游已有的行为。**

比对方法：`git diff --name-status fe086b3a master -- mineru`，再按「上游是否存在该文件」分类，
并对两边都有的文件比对顶层符号集合与路由路径字面量。结论按符号与路径给出，不靠印象；
**不得用 `sync/upstream-4.1.7` 代替上游**。

## 错判修正

用真上游 `fe086b3a` 重测后推翻的四条（都己在对应小节改写，这里集中列出以免以讹传论）：

| 早先的说法 | 机器重测的结果 |
|---|---|
| 「`mineru/queue` 是 fork 也在用的上游模块」 | 真上游**没有 `mineru/queue`**，它是 fork 独有模块（引入提交 `fbcc5257`） |
| 「4.1.7 同步把复合 `ParseService` 带回来了」 | 真上游**没有 `doclib/services/parse_svc.py`**；它是 fork 自有文件（`0a7bb5c9` 引入、`680d56ee` 拆出队列与执行）。「把它带回树里」的是一次 fork 侧合并，不是上游 |
| 「上游 doclib 有共享队列提供的待排上限」 | 上游 doclib 用 `parses` 表排队，**本来就没有待排上限**（上游 `parse_queue_svc.py` 无 `max_pending`/`pending_count`）——fork 在这一点上与上游一致 |
| 「上游 jobs 是队列即状态机，一份代码两种语义」 | 上游 api_server 是 Tasks 原生（`include_router(build_task_router(...))`），**无 `JobStore`、无 `/v1/parse/jobs`**；`JobStore` 与 `resume_pending` 都是 fork 自己的旧实现 |

两条止得住的结论：上游 doclib 启动恢复就是 `UPDATE parses SET status=failed WHERE status=parsing`
且不动 pending（与 D-14 S1 的立场一致）；上游 `create_app` 用 `resolve_server_tiers(tiers, vlm_config=…)`
做 auto 启动校准，`_preload_server_models` 不接 `language`（OCR 语言在请求级）。这两条曾
是 P3 真正的 fork↔上游行为差，**已在 P3 消除**（见下节）。

## P3 落地：启动校准、preload 签名、模型准备按实际开放档位

三条行为差都按上游形状接入，`mineru/parser/api_server.py` 一个文件，没新增文件。

1. **`auto` 不再归一为固定上限**。`tier` 与 `tiers` 都未声明时走
   `server_tiers.resolve_server_tiers(None, vlm_config=…)` → `recommend_tiers()` 做本进程
   一次设备选型，拿实测集合当开放档位；显式 `tier=` 上限或显式 `tiers=` 列表仍是人工
   声明，不跑校准（上游同一条规则）。`_normalize_server_tier` 里的「本 fork 不做硬件推断」
   随之作废，它现在只在非校准路径上把 `auto` 归一为产品默认上限。
2. **模型预热不读启动期 `--language`**（上游同形：`_preload_local_models()` 不收参数）。
   这不是对齐而好看：`hybrid.py` 的 `get_wireless_table_model` / `get_wired_table_model`
   写死 `lang="ch"`，而旧代码用 `--language` 预热同一对模型——`--language en` 时暖的是
   运行时永远不会要的变体，白占一份显存，真正要用的仍是冷的。`--language` 继续被接受
   并校验、照旧发布到 `app.state.language`，只是不再进预热；OCR 语言是请求级的事。
3. **依赖预检与预加载改看实际开放档位**（`model_tier_for_server_tiers(server_tiers)`，
   发布为 `state.model_tier`）。旧写法看服务级上限，`create_app(tiers=("flash",))` 仍会去
   预检 VLM / 预加载 Hybrid 模型——声明只开放 flash 却准备 standard 的模型，既多装依赖也
   多占模型。只开放 flash 时模型档位是 `None`，预检直接跳过。

顺带补上 `state.server_tiers`（上游有这个字段，fork 之前只有 `state.tier` / `state.tiers`）。

**这是默认启动语义的变更**：不写 `--tier` 的部署，启动时多一次设备选型（缓存命中则很
便宜；需要测速时按 `docs/next/tiers.md` 的 ONNX 策略走），弱机器上开放档位可能比旧版低，
`/v1/tiers` 公布集合随之变化，请求更高档位会被拒。认为不该在启动时做推断的，用
`--tier standard`（或 `--tiers`）写死即可，这条路不跑校准。ADR-0041 P3 要求采用上游结构，
ADR-0022／ADR-0024 的复核结论是：上限展开、精确集合、远程 VLM 不扩档位这三条语义都没动。

解跳验证：`test_task_tiers` / `test_native_server_contract` / `test_parser_api_status` /
`test_tier_recommendation` / `test_vlm_remote` / `test_parser_api_ocr` 六个模块解跳全绿；
`test_parser_model_preload`（4 条）、`test_vlm_config`、`test_model_backend_selection` 的文件内
D1 skip 标记同时删除。`test_vlm_config` 那条环境断言按 fork 事实改准：
`configure_global_log_level` 会写 `LOGURU_LEVEL` 供 spawn 的子进程继承，这是 fork-only 的
保证，不是 VLM 配置泄漏；该用例要守的是后者。全量 **4835 passed / 571 skipped**。

仍红的三个文件留在跳过表里，原因实测过：

- `test_hardware_info` 7 条：`mineru-kit hardware ... --help` 把 `fastapi`、`httpx`、
  `mineru.parser`、`mineru.model.download` 拖进了进程——重依赖没有按需惰性。与 P3 无关，
  是入口惰性问题。
- `test_hardware_recommendation` 1 条（`[12-expected3]`）：12 核 CPU 时期望开放
  `flash,basic,standard`，fork 实测多一个 `advanced`。当时写作「`TIERS_BY_SERVER_TIER["standard"]`
  按 ADR-0024 **含** advanced，上游不含，是立场差异」——**该诊断已作废**，它既违反 fork 自己的
  ADR-0017 也违反现行 CLI 文档 §3，见下方「D-13 存量复核」的两处更正。
- `test_server_tiers`：65 条里 16 红，而且**会挂在真实 ONNX 设备选型上**（单跑 600s 不退出）。
  当时写作「它假设 `create_app` 不碰设备，需要隔离 fixture」——**该诊断也已作废**，挂死另有原因，
  见下方「D-13 存量复核」续。

门禁基线随之从 `6 failing / 322 passing` 改为 `6 failing / 237 passing`：**失败位置不变**，
少的 85 条来自 `test_task_tiers` 与 `test_native_server_contract`——它们已解跳、由正常套件
跑，门禁不再重复跑一遍。基线用 `check_tasks_parity.py --update` 重写，理由写在提交里。

## 上游同步时的固定动作

按顺序做，每条都有可跑的命令或可 grep 的位置。跳过任何一条，后面几轮就会以「行为静默改变」
的形式还债——D-14 S2 就是这个坑自己踩出来的（同步把已删的复合服务带了回来，没人发现）。

1. **重新数一遍差异面**：`git diff --numstat sync/upstream-4.1.7 -- mineru`，按「上游有无该文件」
   分类，再对两边都有的文件比顶层符号与路由字面量。结论写进本页，不靠记忆。
2. **处理 delete/modify**：`mineru/doclib/services/parse_svc.py` 默认保持删除（结构优化轮删过、
   D-14 S2 又删一次），合完 grep 一遍确认新代码没引用它。不要为了消除冲突把它带回来。
3. **跑四条门禁**：`scripts/ci/check_tasks_parity.py`（Tasks 面失败位置与基线比对）、
   `scripts/ci/check_full_suite_identity.py`（完整套件按测试身份比对，新增红自动单跑复核定性，
   见「D-26 结案」一节）、`test_doclib_architecture.py` 的 doclib→`mineru.queue` 禁令、
   `test_tasks_architecture.py` 的队列消费者清单。前两条防「行为静默改变」，后两条防「上游结构
   重新接线」，红了就是引用面变了。
4. **检查跳过表**：`tests/unittest/conftest.py` 的 `collect_ignore` 与 `SYNC_DEFERRED_SKIPS`。上游
   结构接入后应删条目，并整组跑一次拿**真实通过数**（D-14 S1 那轮是这么发现「八个模块其实
   只差接线」的，P3 那轮同样：五个模块解跳 = 310 passed / 0 failed），不要按条目估工作量。
   当前存量（**2026-11-12 实测**，别再照抄本节旧数字——这里曾长期写着「ignore 22 条 ＋跳过表
   17 个模块」，实际早已缩到一半）：**`collect_ignore` 8 条**（7 条属 D1／D2 延后，1 条是 D-29 的
   `test_resource_retention.py`）＋**跳过表 8 个模块**（1 条理由：api-server 采用上游 Tasks／tier
   协商／启动校准结构）。重测方法：`import tests.unittest.conftest` 后数 `collect_ignore` 与
   `SYNC_DEFERRED_SKIPS`，不要凭记忆。改了清单就要用 `check_tasks_parity.py --update` 重写门禁
   基线，并写清基线数字为什么变。
5. **重启语义对表**：若上游改了 jobs／tasks 的恢复路径，对照 `mineru/tasks/journal.py::recover`
   的非终态扫描与 `mineru/doclib/app.py` 的启动恢复。两边的 pending 含义不同（jobs 侧镜像行没有
   执行体→标中断；doclib 侧 pending 行就是队列→保持 pending），不要互相「对齐」。
6. **重查 fork-only 增量**：下面「fork-only 的额外保证」那节逐条确认仍然存在（跨重启记录、429
   准入、`queued_ahead`、`task_output_formats` 等）。它们不会被上游删掉，但会被上游的结构性
   改动架空。
7. **接口文档跟代码对一遍**，不要只改用户文档。三个可机检的点：`/v1/health` 的 `features`
   字段列表 vs `HealthFeatures`；`api/responses.md` 与 `api/parse-jobs.md` 的错误码表 vs 代码里
   真实抛出的 `code`；`api/README.md` 的端点表 vs 遍历 `create_app().routes`。D-13 P4 就是在这
   里查出四处错：`features` 缺 `parse_sources` 与 `output_formats`；429 只列了
   `rate_limit_exceeded` 少了 `queue_full`；端点表根本没有 jobs 面；`parse-jobs.md` 从没说清
   jobs 与 Tasks 的关系（`queued_ahead` 一个字段都没写）。用户文档写了对照而参考文档跟不上，
   等于把不一致从一处搬到另一处。
8. **拿真实 HTTP 路径抽验 fork-only 保证**，不要只跑单元级的 helper。上一轮就靠这条发现：
   429 准入用 `journal.reserve()` 造待排行，而生产路径根本不经过 `reserve()`——单元全绿，线上
   上限从未触发过。至少跑一次：建应用 → `POST /v1/parse/jobs` → 查镜像类型与 `queued_ahead`
   → 重启一次查旧 `job_id` 仍 200。

## 总量

> 下表是那一轮审查时的计数。之后的 D-13 P1 与 D-14 S1/S2 改了文件集合，各轮自己的机器计数
> 记在对应小节（D-14 S2 一节末尾是最新一份，含首次删除上游文件）。

| 类别 | 文件数 | 说明 |
|---|---|---|
| fork 全新模块 | 11 | 纯增量 |
| 上游文件、fork 有改动 | 16 | 其中 15 个**未删除任何上游符号** |
| 有实质重写的上游文件 | 1 | `mineru/parser/api_server.py` |

fork 全新模块：`parser/{api_errors,jobs_bridge,jobs_contracts,jobs_outputs,jobs_projection,jobs_service,jobs_translate,monitor_routes,payload_bytes}.py`、
`tasks/journal.py`、`utils/service_url.py`。

那 15 个上游文件里 fork **只加不删**，加的东西一共 6 个符号：
`integrations/docvortex.actual_parse_tier`、`parser/task_backend.translate_options_for_execution`、
`tasks/contracts.{OutputFileRef,OutputFiles,TaskPagesProgress}`。其余改动是小段增补
（`queue/store.py` 的 `delete`、`doclib/services/search_svc.py` 的 `file_name`/`filename` 双读、
`types.py` 再导出、`version.py` 版本标签等）。

**上表的两个后续变化**：D-14 S1 让 `doclib/app.py` 与 `doclib/background/parse_worker.py` 从「与上游
一致」变成「有改动」（它们原本与上游逐字节相同）；D-14 S2 删了一个上游文件，因此「fork 只加
不删」这句从本轮起不再成立——删除理由与同步规则见 D-14 的 S2 一节。

**例外**：D-14 S2 删除了一个上游文件（`mineru/doclib/services/parse_svc.py`），所以「只加不删」
在本轮之后不再成立。删除的理由与同步时的处理规则记在下面 D-14 的 S2 一节。

## 唯一被替换的上游行为：jobs 的执行实现

上游 4.1.7 的 `api_server.py` 里仍有 `JobStore` / `_JobRecord` / `_run_job` / `_ZipDataWriter`，
即上游保留「POST 建 jobs + 自有存储执行」这条路，但**删掉了 `GET /v1/parse/jobs/{job_id}`**
（该路径在上游文件中只作为 links 与提示文案的字面量出现，没有路由注册）。

fork 的处理是 ADR-0041 D1-a：

- 删掉 jobs 的第二套执行状态机，改为**Tasks 内核单一状态机**；
- jobs 的读写口变成**只读投影**（`jobs_service` / `jobs_projection`），并保留跨重启可查
  （`tasks/journal.py` 镜像到 `queue.QueueStore`）；
- 上游删掉的 `GET /v1/parse/jobs/{job_id}` 与 `GET /v1/files`，fork **继续提供**，作为投影。

所以这里不是「上游删了、fork 也跟着删」，而是：**上游保留实现、fork 换成投影**。
对外形状由 `tests/unittest/test_api_jobs_contract_snapshot.py` 作为退出闸门守住。

`_error_response` / `_raise_api_error` / `ApiServerError` / `ErrorDetail` / `ErrorResponse`
从 `api_server.py` 消失，是**搬迁**到 `parser/api_errors.py`，不是删除——公开异常类必须只有一个，
否则 except 分支会漏接，直接变 500。

## 行为差异——逐条核实后的结果

上一版列的「四处分歧」里有一处是误报，本轮改以真上游 `fe086b3a` 为基准逐条 grep 核实。

| 之前写的 | 核实结果 |
|---|---|
| strict / `extra="forbid"` 是 fork 收紧 | **误报**。上游自己的 `tasks/contracts.py` 就是 `ConfigDict(extra="forbid")`，它的 `api_server.py` 同样用 `_PYDANTIC_CONFIG`。两边一致 |
| 上游启动期按硬件算 tiers、fork 不做 | ~~真实差异~~ **已消除**（P3）。真上游 `api_server.py:1823` 走 `resolve_server_tiers(tiers, vlm_config=…)`，fork 之前把 `auto` 归一为产品上限；现在 fork 同形，见「P3 落地」一节 |
| 默认只用第一张卡 | 是**默认值**差异：未设置时写入 `"0"`，已设置（含空串）原样沿用 |
| 启动期预加载模型的签名多一个 `language` | ~~真实差异~~ **已消除**（P3）。上游是 `_preload_server_models(tier, *, vlm_config=None)`；fork 现在同形，且预热不再读 `--language`（`hybrid.py` 的表格模型写死 `lang="ch"`，旧写法暖的是运行时不会要的变体）。见「P3 落地」一节 |
| 过期产物在读取口当不存在 | **真实**，fork-only 的额外收紧（上游 `get_file` 不判过期） |
| jobs 实现换成投影 | **真实**，见上节（D1-a） |

所以真正的差异有三条，且都不是「改了上游已有的对外行为」：一条是**额外加严的读取门**，
一条是**内部实现换成投影而对外形状守住**，一条是**auto 不做硬件校准**（fork 有意不做，但它是
行为差异，不能当误报划掉——见 backlog D-13 的 P3）。其余均为增量。

## 镜像行类型错位：三条保证在生产路径上静默失效

P1 把 jobs 路由翻到 Tasks 内核之后，镜像写入从 `journal.reserve()` 改成了「TaskStore 推进 +
`journal.update()`」。`update()` 走 `QueueStore.update_payload()`，而那个 upsert 把 `type` 写死成
队列默认的 `record`；`TaskJournal` 的每一处读取却按 `parse_job` 过滤。journal 看不见自己写的行，连带六处失效：

| 能力 | 失效形式 | 真实后果 |
|---|---|---|
| 429 准入 | `pending_count(task_type=parse_job)` 恒为 0 | `max_pending=100` 形同不存在，过载没有信号 |
| 启动恢复 | 扫不到行，返回 0 | 跨重启的待排镜像行永远占名额（`f242954c` 那条修在真实路径上其实没生效） |
| 过期回收 | 扫不到行 | 镜像永不过期，表只涨不缩 |
| 作业列表 | `list_records()` 恒空 | 镜像里的记录根本不进列表 |
| 跨重启查作业 | `get()` 的类型判定一律 None | 跨重启查旧 `job_id` 其实是 404 |
| `queued_ahead` | 落到队列「按行自身类型统计」 | 把别人的待排行一起算进来 |

发现方式不是跑测试，是重启服务：新提交一条作业，回执写着 `queued_ahead: 101`，而那 101 行
正是上一轮清理测试留下的待排残留。

测试为什么全绿：这些保证的单元用例全部通过 `journal.reserve()` 造行，而 `reserve()` 会正确传
类型——**但生产代码从来不调它**。那条 429 用例甚或就是在测试里 `reserve()` 两条待排行。今后这类「测试自己造前提」的用例要配一条走真实 HTTP 路径的（见上面固定动作第 8 条）。

修法（`deeff45e`）：`update_payload` 的行类型由写入方显式传入（默认 `record`，只在建行时用），
`TaskJournal` 传 `JOB_TASK_TYPE`；迁移 2 把带 `payload.job_id` 的历史行补成 `parse_job`，不带这个
键的行不动。重启后实测：历史行全部 `parse_job`，`recover()` 把 101 行残留标 `server_restarted`，
pending 归零；跨重启查旧作业从 404 变 200 `failed`；新作业 `queued_ahead: 0`。

遗留一条：这类镜像详情的中断原因只在载荷里，HTTP 形状上没有作业级 `error` 对象（jobs 契约把
错误挂在逐文件条目上），记在 backlog。

## fork-only 的额外保证（纯增量）

跨重启恢复（中断的 running 与尚未开始的 pending 都记为 failed，两者都不续跑）、提交点 429 准入、
`queued_ahead`、
Tasks 面按实际输出构造声明 `task_output_formats`、`parse.tier` 报告实际执行档位、
按 surface 选择错误体形状、下载 MIME 与 `Content-Disposition` 对齐并支持单段 Range/206/416、
monitor 只读快照与 TTL 复用、vLLM flashinfer JIT 环境修正、版本标签 `+narrative`。

> 订正（`deeff45e` 之前）：前三条——跨重启记录、429 准入、`queued_ahead`——在**生产路径**上其实
> 已失效一个多轮次，原因见下节。本节的「仍然存在」从 `deeff45e` 起才成立。

## D-14：doclib 的 queue / execution 拆分只差接线（S1 已落地）

> 本节先记录开工前测量，再记录 S1 实际改了什么。**入口与那 8 个模块已经全绿**，
> 剩下的是 legacy `ParseService` 的去留与 `mineru/queue` 的定位。

把 conftest 里 doclib 那组 8 个文件临时解禁跑一遍：**46 passed / 32 failing**
（上一版记的是 45/33，同一批测试的另一轮，差一条是参数化分布，不影响聚类）。

失败聚类几乎全是**签名漂移**，不是语义分歧：

| 数量 | 消息 | 位置 |
|---|---|---|
| 23 | `DoclibServer.__init__() missing 2 required keyword-only arguments: 'config' and 'health'` | `app.py:46` |
| 3 | 模块上没有 `load_doclib_server_config` | `app.py` |
| 3 | `_setup_logging` / `_resolve_log_level` 不认 `global_level` | `app.py:659,664` |
| 2 | `ParseWorkerPool.__init__() got multiple values for argument 'num_workers'` | `app.py:181` |

**顺手查出一个真实缺陷**（S1 已修）：doclib server 的入口在树里就是坏的，不是"测试没跟上"。

```
app.create_app()  → NameError: name 'config' is not defined
app.main()        → NameError: name 'config' is not defined
```

`create_app` 在 `cfg is None` 时读模块级 `config`（不存在），而 `DoclibServer` 早已改成
`(state, *, config, health, title)`——**新形状已经落地，老调用点没跟着改**。这条被那组 skip
盖住了：能被它抓到的测试正好全在跳过表里。

拆分本身其实**已经做完**：`parse_queue_svc.py`（455 行）、`parse_execution_svc.py`（599 行）都在树里，
`ParseWorkerPool` 的测试也已经按 `(queue_svc, execution_svc, num_workers=…)` 调用。当时缺的是接线
（下面这份清单就是 S1 收的内容）：

- `create_app` / `main`：换成 `load_doclib_server_config()`，构造 `DoclibServer(state, config=…, health=…)`；
- `_setup_logging` / `_resolve_log_level` 增加 `global_level`，语义是**显式的 `doclib.log.level` 优先**，
  其次进程级 global，再默认；
- `app.py:181` 的 `ParseWorkerPool(state.parse_svc, …)` 改成传两个 svc；`parse_svc` 目前仍自己持有
  `QueueStore`（`parse_svc.py:41,275` 等 6 处），这部分是真正要搬的；
- **6 处 `get_health()` 调用的是已经不存在的符号**（`app.py:57,227`、`parse_svc.py:1247,1269`，
  另有模块级 helper 里的 `:1585,1617`）。`background/parse_server_health.py` 里没有 `get_health`，
  也没有模块级单例——健康状态已经改成**每个应用持有一个 `ParseServerHealth`**（见
  `parse_server_state.py` 的类说明）。实测：

      from mineru.doclib.background.parse_server_health import get_health
      → ImportError: cannot import name 'get_health'

  其中一处就在 `create_app` 的 `startup()` 里，也就是说 **doclib server 连启动都会 ImportError**；
  其余在 doclib 解析路径的探测分支上。这些调用点是旧「模块单例」设计的残留，属于 D-14
  要一并收的接线活，不是新 bug。S1 之后 `app.py` 里的 2 处已清零，剩下 4 处全在 legacy
  `ParseService` 里（S2 的内容就是决定这个类的去留，而不是再给它加别名）。

### S1 落地记录

改动集中在 `mineru/doclib/app.py`，外加 `ParseWorkerPool` 的构造签名和执行服务的一个公开兜底口：

- `create_app(cfg)`：`cfg` 省略时走 `load_doclib_server_config()`（在配置锁内生成或复用本机凭证），
  显式传入时**只做深拷贝**，不再读进程默认配置——两个应用因此互不干扰，快照也不受调用方
  后续修改影响；
- `DoclibServer(state, config=…, health=…, title=…)`：健康对象每应用一个，`startup`、`shutdown`
  与健康探测服务共用同一个；
- `main()` → `_run_server(cfg)`；启动日志里的级别来源改为「显式 `doclib.log.level` 优先，其次进程级
  `log.level`」，不再比较 `cfg is config`（那个模块级 `config` 已不存在）。`_startup_config()` 里有一处
  `isinstance(loaded, LoadedConfig)` 收敛：真实入口返回 `LoadedConfig`，上游测试替身直接返回
  `Config`——保留替身形状，不改上游测试文件；
- `_setup_logging` / `_resolve_log_level` 增加 `global_level`；
- `startup()` 组装 `IngestService` + `ParseQueueService` + `ParseExecutionService`（平级，共用同一个
  `health` 与同一个 `ingest_svc`），`WatchLoop` / `IngestWorkerPool` / `ScanService` 接 `ingest_svc`，
  `ParseWorkerPool` 按 `(queue_svc, execution_svc, *, num_workers=…)` 构造；执行服务补一个公开
  `fail_task` 作为工作池兜底入口，工作池不再碰私有方法；
- 重启恢复不再经过 `QueueStore`：`parsing` 行就地 `failed(server_restarted)`（`COALESCE` 保留已有
  错误码），`pending` 行保持 pending，不自动续跑；
- 退出顺序改成「先取消后台任务，再停本应用的托管进程与组件」：在途探测若在组件收尾之间
  返回，会按「托管进程不见了」重新拉起，这正是 `test_doclib_lifespan` 那条要守的窗口。单个
  组件 `stop` 失败不再跳过后续资源，收尾整体 shield 到跑完再传播取消。

**验收**：那 8 个模块整组解禁后 **78 passed**（比原估的 29 条多，因为入口一通，路由依赖的
队列/执行服务也就通了），conftest 里 doclib 那组 skip 条目已删除；全量 **4459 passed / 829 skipped**
（含为入口新增的 3 条 `test_doclib_entry_wiring`）。
真实入口也跑通了：`python -m mineru.doclib.app` 起服务、`flash` 解析由工作池从 `parses` 表取走
并完成，退出干净。注意 `mineru server start`（`mineru/cli/commands/server.py:247`）拉的就是
这个入口 —— 在 S1 之前它必然启动失败，只是没有测试经过那条 CLI 路径。

### S2 落地记录：删掉 legacy 复合服务

**决定：删除 `mineru/doclib/services/parse_svc.py`（1815 行）**，不保留委托壳，也不加路径别名。

- 归因更正（见开头「错判修正」）：文件**不是上游带回来的**。上游从来没有它；它是 fork 自己的
  实现（`0a7bb5c9` 引入），在 `680d56ee`「拆分 doclib 队列与执行」后没删干净，又在 fork 侧的
  合并里活了下来。上游 doclib 一直就是 `ParseQueueService` + `ParseExecutionService`。所以本
  切片是**删掉 fork 自己多余的一份实现**，不是「不重复上游的半成品」；结构优化轮早已删过它
  （archive 第七批），那一轮的方向本来就是向上游结构收敛。
- 删前机器核实它是死代码：除 `tests/unittest/test_doclib_queue_integration.py` 外，仓库内没有任何
  生产模块或测试引用它；顶层 29 个符号里除 8 个私有 helper 外都在 `core/` 或平级服务里有归口；
  `mineru/doclib/services/__init__.py` 也没导出它。那 7 个用例断言的全是 QueueStore 镜像语义
  （提交/领取镜像、complete/fail、queue_full、backfill、队列隔离），没有一条落在在线路径上。
- 旧缝随之清零：6 处 `QueueStore` 所有权与最后 4 处 `get_health()`。`mineru/doclib/` 现在一处
  `mineru.queue` 导入也没有。
- 丢掉的覆盖分两类处理：镜像语义随实现一起退役，不补；「跨重启恢复」这条承诺不能没人看，
  已在 `test_doclib_entry_wiring.py` 补一条——`parsing` 行就地 `failed(server_restarted)` 并解锁，
  `pending` 行原样留着不续跑。完整生命周期（request→acquire→process→done 与 `no_accessible_file`）
  在 `test_doclib_cache_semantics.py` / `test_doclib_parse_services.py` 已有覆盖，不是本次新开的洞。
- 顺带校准了一条本来就标着「按 doclib 收口轮再校准」的门禁：`test_doclib_architecture.py` 的旧协议
  转换边界用例解除跳过（入口又只剩 `core/middle_json.py`），并新增一条静态门禁：`mineru/doclib`
  下任何模块不得导入 `mineru.queue`。前者从 skip 变 pass，后者既防镜像以另一种形式回来，也防
  上游同名文件在下次同步时重新接上。
- 代价：复合服务经共享队列 `max_pending=100` 提供的 doclib **待排上限**与 `queue_full` 错误码
  一起消失。上游没有 `mineru/queue`，它的 `parses` 表排队本来就没这个上限——**删掉它是回到上游
  语义，不是偏离上游**（这条推翻了早先的写法）。要不要加准入记为 backlog D-17。
- 同步提示：上游没有这个路径，所以下次同步不会在这里遇到 delete/modify。要盯的是上游
  `parse_queue_svc.py` / `parse_execution_svc.py` 的行为变动（它们才是上游文件）。

**本轮后的差异计数**：旧口径（vs fork 侧合并分支 `sync/upstream-4.1.7`）新增 18、改动 14；新口径
（vs 真上游 `fe086b3a`）新增 38、改动 49、**删除 0**。早先那句「fork 第一次删除上游文件」作废：
`doclib/services/parse_svc.py` 在真上游树里不存在，删的是 fork 自己的死文件。

### S3 落地记录：引用面收进一条缝，D-14 结束

机器核实的引用面（除 `mineru/queue/` 自身）只有四处：`tasks/journal.py`、`parser/api_server.py`、
`kit/commands/api_server.py`、`kit/commands/queue.py`，加上 `monitor/snapshot.py` 的函数内惰性导入。

- 把 `api_server`（上游冲突面积最大的文件）和 `kit api-server` 里的 `from ..queue import
  QueueFullError, default_queue_db_path` 改成从 `mineru.tasks.journal` 取：journal 新增
  `default_job_db_path()` 并把已有的 `QueueFullError` 显式导出。抛的还是同一个类，所以 429
  `queue_full` 与现有测试的异常相等关系没变（真实入口探测：默认路径仍解析到
  `$MINERU_HOME/queue.db`，显式 `--job-db-path` 仍原样使用）。
- 新增静态门禁（`test_tasks_architecture.py`）：除本包外引用 `mineru.queue` 的模块必须恰好等于
  {`tasks/journal.py`, `kit/commands/queue.py`, `monitor/snapshot.py`}。`mineru/queue` 是 **fork 独有
  模块**（上游 4.1.7 树里没有），所以这条防的不是上游重新接线，而是 fork 内部改动或合并解决
  冲突时把队列重新接成第二个状态机。
- 队列那半（`claim` / `reclaim_stale` / `WorkerPool`）核实为**无生产调用方**：执行在 `TaskStore`，
  doclib 在 `parses` 表。保留作为批处理接入点（`test_queue_worker.py` 看着），不退役也不当作现役队列。
- 诚实结论：**D-14 的「可选后端」只对 doclib 与不走 jobs API 的入口成立**。对 jobs 路径它仍是
  硬依赖——ADR-0041 D1-d 选了「复用 `QueueStore`、不新增存储实现」，本轮不逆着那个决定偷偷加
  一层后端抽象。要不要一个无队列的 jobs 模式是产品决定，记为 backlog D-18。
- 对照上游（新口径）：上游**根本没有 `mineru/queue`**，也没有 jobs 面（真上游 api_server 里
  `parse/jobs` 出现 0 次，只挂 `build_task_router`）。所以「jobs 依赖队列」完整属于 fork 自有
  形状，不是对上游行为的偏离；上游在这一带的形状就是纯内存 Tasks。

**验收**：全量 **4456 passed / 828 skipped**（新增一条门禁用例），Tasks 门禁 no drift；服务侧对
`mineru.queue` 的引用从 2 个模块降到 0，doclib 仍是 0。D-14 到此结束；遗留的产品决策在
D-17（doclib 待排上限）与 D-18（jobs 无队列模式）。

## 跨重启的 pending 归属（比较 D-18 时发现，已修）

对照上游两个选项时挖出一个 fork 独有的缝：`journal.recover()` 原先只扫 `running`，而 Tasks 内核是
内存态——重启前“已接单但未开始”的作业，它的 pending 镜像行从此无人认领。机器实测（同进程内
模拟新进程）：

```
recover() 改了几条 : 0
recover 后        : pending | is_terminal: False
counts            : {'pending': 1, 'running': 0}
jobs 投影          : pending          ← /v1/parse/jobs 永远显示 pending
再 reserve        : QueueFullError | queue is full: 3 pending task(s), max_pending=3
```

三个后果串起来就是事故：非终态 → `collect_expired()` 永不回收 → 继续计入 `pending_count` →
**反复重启会把 429 准入越吃越死直至永远 429**，同时 jobs 面挂着一条不会动的 pending。

- 对照更正：上游**没有这条问题**——它没有 jobs 面也没有镜像行，TaskStore 就是内存态。「用
  `resume_pending()` 真的重跑、payload 重建不出就标 `failed(no_request)`」那套是 **fork 自己的旧
  实现**（F1 之前的 `JobStore`），不是上游的做法。早先把它当上游对照，是因为拿错了基准。
- fork 的收法跟已有立场一致（恢复不续跑）：启动扫非终态行，`running` 与 `pending` 都标
  `failed(server_restarted)`，错码同一个、描述分开（`RESTART_ERROR_MESSAGE_QUEUED`）。不选 resume：
  镜像 payload 只存选项与文件名，本来也重建不出原始请求。
- **doclib 相反且是对的**：那边 `parsing` 行标中断、`pending` 行保持 pending——parses 行就是队列
  本身，重启后 worker 会接着领取。这不是 fork 自创：上游 4.1.7 的 `app.py` 就是
  `UPDATE parses SET locked_at = NULL, status = failed WHERE status = parsing`，同样不动 pending。
  两张表的 pending 不是同一种东西，不能互相「对齐」。
- 测试校准：`test_api_server_queue.py::test_create_rejects_when_queue_full` 原先在启动前写待排行，
  新语义下会被启动扫描吃掉→202。改成启动后再写（它测的是准入，不是恢复）；新增
  `test_restart_marks_queued_records_as_failed` 钉住新语义：两行变 failed、名额回到可用、二次
  recover() 为 0。这个失配本身是好消息：它证明启动扇描真的在跑。

## office 用例偶发失败：追捕记录（未定位）

`test_pdf_analyze_visual_blocks.py::test_doc_analyze_office_returns_model_json_without_pdf_processing`
在 xdist 全量里偶发 `StopIteration`（先后见过 `[ppt]`、`[odt]`），单独跑该文件全绿。

已排除：`stage_timer`（无人设 `MINERU_PROFILE_STAGES`，office 链上也没有它）、docvortex 的
perf_counter（都在 PDF 路径）、环境变量继承与 setenv 泄漏。生产侧 `analysis/office.py:39,41`
正好读两次表，是确定的。

计时桩已改成会带调用栈失败（`_PerfBudget`，预算仍是 2 次）。之后跑了约 48 轮全量
（每轮 4370 passed，约 51 秒一次）：**桩一次也没开枪，office 用例一次也没红过。**
期间出现过 1 次别的失败，但那轮**不是**桩报告的——它的身份和消息**丢了**，因为循环把每轮
日志写到同一个文件名，只在匹配到桩的标记时才留存。这是探针毁掉自己证据的第三次，写法上要
避免：每轮独立文件名，任何非零失败都留存，不是只按预期标记留存。

重跑配方（每轮约 1 分钟，失败轮自动留存）：

    for i in $(seq 1 40); do
      .venv/bin/python -m pytest tests/unittest -q -n 8 --no-cov --tb=long \
        --junitxml=/tmp/f_$i.xml >/tmp/f_$i.log 2>&1
      grep -l "perf_counter 被调用" /tmp/f_$i.log
    done

观测频率约 1/50，所以要把样本拉到几百轮才谈得上定位。桩已经armed——真撞的时候，它会自己
报出多按一次表的那个调用点。

## Router 默认不认证，是上游设计还是 fork 漏改

真实服务 smoke 里 `GET /v1/usage` 经 Router 直接返回 200，查下来**不是 fork 的漏改，是上游
设计**，两边代码在这条路上完全同源：

- `kit/router/cli.py`、`admin.py`、`proxy.py`、`tasks.py` 相对上游**零差异**；
- `kit/router/app.py` 相对上游只有 **+2 行注释**（source 词表聚合那条），没有删除或改动任何
  认证代码；
- 认证中间件只在配了 key 时安装（fork `app.py:404`，上游同一处同一条件），开关是
  `--admin-api-key` / `MINERU_ROUTER_ADMIN_API_KEY`；
- 无论配没配，`_caller_scope()` 都从 Authorization 派生不可逆的调用方资源 scope。

所以「Router 默认开放」不该被当成缺陷去改。真实部署里它是**内部组件**：要么放在 TLS 终止代理
后面并显式给 `--admin-api-key`，要么只监听内网。要注意 router→worker 那一跳转发的是**客户端的**
Authorization（`forwarded_headers` 只滤 hop-by-hop 与 proxy 头），所以真正干活的 worker 仍然被
它自己的 key 守着——上一节修的正是这条链上的状态码透传。

## 已知未对齐项

上游 Tasks 面测试当前 8 条真实失败（另有一批**环境**红，见下面「当前 venv 的 DocVortex
原生扩展缺失」一节，别把它们读成回归）：

- 4 条是 jobs 轮询路由与全局 `/v1/files` 的存在性（上节的实现替换所致，按 D1-a 保留）。
- `test_tasks_only_routes_and_health[api]`（`test_task_api.py:1166`）：上游要求 OpenAPI 里
  `/v1/uploads*` 与 `/v1/parse/jobs*` 都不存在。`/v1/parse/jobs` 是立场；但 `/v1/uploads`
  在 fork 是**自引用**的——`api_server.py` 就把这个 URL 发给客户端。删它是公共 API 删除，
  需要决定；把它从 OpenAPI 里藏起来只为测试变绿更糟（路线存在而文档不写）。
  **按立场保留，此处记录代价。**（2026-11-12 续：这条已落成断言——api-server 侧断投影存在且与
  Tasks 状态一致，Router 侧断与上游同形；函数改名为 `test_removed_entries_gone_and_projection_surface_kept`，
  见本文 D-13 一节。代价没有变，变的是它不再是红。）
- 2 条 `test_task_split_responses`：OpenAPI 里 `DELETE /v1/files/{file_id}` 的存在性
  （上游是 405/不存在，fork 保留了 jobs 时代的删除路由）。同 D1-a。
- 2 条 `test_engine_dead_lifecycle`：engine 失败时上游要求 `503` + `engine_dead`，fork 发
  `200` + `model_preload_failed`。这条**不是**立场，是待修的行为差异。
- 2 条 `test_task_http::test_real_gradio_handler_uses_tasks_and_saves_artifacts`：断言上游
  Gradio 的状态面板结构，fork 的 WebUI 是自有实现（D-15）。

已消除、不再计入差异：`test_hash_preflight_sends_only_missing_file_bytes[router]`
（带错误凭证经 Router 的 401→502）本轮实测转绿——根因是错误体形状，不是传输层，见下面
「2026-11-12 收敛轮」。

逐条定性见 `tests/unittest/conftest.py` 表旁注释，数量由 `scripts/ci/check_tasks_parity.py`
按测试身份统计；整表复核用 `MINERU_SYNC_PROBE=1`（见「复核开关」一节）。

## 2026-11-12 收敛轮：错误信封、OpenAPI 组件名与帮助路径

这一轮的原则是**能对齐的先对齐，立场才留著**，并且每条都先实测再改表。

**错误信封按 surface 分形，文档与运行时必须一致。** 之前 `api_server` 的每条路由都把
fork 的 jobs 错误模型（带必填 `type`）写进 OpenAPI，但出口 `_error_response_for_path`
只对 jobs 前缀发那个形状——于是 Tasks 面的路由**文档描述的是自己不发的形状**。本轮：

- `_ERR_*` 映射改用上游的 `mineru.tasks.contracts.ErrorResponse`；只有 `/v1/parse*` 用
  新的 `_JOBS_ERR_*`。`/v1/health` 的内联 `responses` 同样换成上游模型。
- `JOBS_SURFACE_PREFIXES` 从 `("/v1/parse/jobs", "/v1/files", "/v1/parse")` 收窄到
  `("/v1/parse",)`。依据是快照只在 `/v1/parse/jobs*` 上钉住带 `type` 的信封
  （`test_api_jobs_contract_snapshot` 的 `ERROR_ENVELOPE_KEYS` 只出现在那两个端点），
  `/v1/files*` 没有任何契约钉它，取上游形状。
- Tasks 面的 `param` 缺省时**不再发 `"param": null`**，整个键不出现——上游就是这样的。
- `HTTPException` 与未捕获异常处理器也走 `_error_response_for_path`，不再固定发 jobs 形。

**OpenAPI 组件名归还上游。** fork 的 `api_errors.ErrorDetail` 与上游的
`tasks.contracts.ErrorDetail` 同名，FastAPI 遇到同名模型会把**两个都**改成模块限定名，
于是公共契约里的 `ErrorDetail` 消失（`test_api_error_contract` 的 `KeyError`）。fork 的模型
改名 `JobsErrorDetail` / `JobsErrorResponse`，上游那个重新占回 `ErrorDetail`。这是纯命名，
jobs 面的体一个字没变。

**帮助路径不再拖重依赖。** `mineru/kit/commands/__init__.py` 一律 eager import 全部命令
模块，`mineru-kit --help` 因此把 `fastapi` / `httpx` / `mineru.parser` / `mineru.config`
拖进进程（`test_hardware_info` 的 7 条红）。改成显式映射 + `__getattr__` 惰性加载后，
帮助与版本路径零重依赖，符合 AGENTS.md 的惰性加载规范。

**跳过表缩短——以及一次方法上的自我纠正。** 新增 `MINERU_SYNC_PROBE=1` 把两张延后清单整体
放开来跑，第一轮**按单文件结果**把 `collect_ignore` 从 22 项缩到 7 项、`SYNC_DEFERRED_SKIPS`
从 17 项缩到 5 项。随后用 HEAD 与改动后各跑一遍完整套件（`-n 8`）按测试身份对照，结论是
**多 75 条红、0 条转绿**：那批文件单文件跑绿，进并行套件就红。已按实测把 7 个文件放回表里，
并把判据写进 conftest——**解跳的门槛是「完整套件里不新增红」，不是「单独跑绿」**。

真正净收敛的是这些（对照 HEAD 逐身份确认不新增红）：`test_api_error_contract`（本轮错误信封
改动）、`test_async_job_lifecycle`、`test_flash_csv/epub/html/ofd`、`test_gradio_task_cancellation`、
`test_kit_gradio_image_names`、`test_task_file_states/outputs/response_contract`，以及
`test_hardware_info` 的 7 条真红转绿（入口惰性修复）。

对照同时翻出两条此前被跳过表盖住的东西，已登记为 D-26（测试隔离缺失）与 D-27（WebUI 转换
服务不认识 api-server 的 URL 源，`ValueError: Unknown source type`）。**这就是跳过表的真实代价：
它不只盖住已知差异，也盖住新长出来的差异**——所以每轮收敛都要跑一次完整套件对照，光看
`check_tasks_parity.py` 那 6 个 Tasks 文件是不够的。

## D-28 修复：命令门面与 `launch_gradio` 的签名漂移

**这条不需要产品决定。** 我上一轮把它登记成「要先决定两个 CLI 选项的去留」，那是错的——fork
自己的规范早就定了，只是代码没跟上。三处依据：

- `docs/next/cli/mineru-kit-webui.md` 的选项表只有 `--tier`（默认 `auto`），**没有** latex／language 选项；
- `docs/{en,zh}/usage/cli_tools.md` 明写「旧参数 `--api-server-tier` 已移除」；
- 上游派生的 `test_kit_gradio.py:805-817` **要求** `launch_gradio` 对 `api_server_language`／
  `api_server_ocr_mode`／`api_server_no_*` 抛 `TypeError`。也就是说这些关键字被明确禁止存在，
  而命令门面正在传它们。

改的只有 `mineru/kit/commands/webui.py`：只留 `--tier`（删 `--api-server-tier` 别名）、默认 `auto`、
按 `SERVER_STARTUP_TIERS`（含 `auto`，与 `ManagedLocalApiServer` 和 `launch_gradio` 同一套取值）
校验、以 `tier=` 转发；删掉两个**没有任何消费者**的选项 `--api-server-language`／
`--latex-delimiters-type`——全仓 grep：`latex_delimiters` 在 `mineru/kit` 下零引用，托管 server 的
命令行里也没有 `--language`（`test_kit_gradio.py:803` 还专门断言不能有）。顺带这个入口不再顶层
import `model.ocr.language`，帮助路径更轻。

**当初测试为什么看不见**：唯一覆盖它的 `test_kit_gradio` mock 掉了 `launch_gradio`，签名漂移因此
不可见。现在由 `tests/unittest/test_kit_webui_forwarding.py` 用 AST 静态断言「命令门面转发的关键字
⊆ `launch_gradio` 参数集」，不导入 gradio、不 mock——这类缺陷再长一次就会直接红。同时删掉
`test_kit_commands.py` 里的 ADR-0039 webui 跳过 helper（常量＋4 处调用）：那 145 条现在全绿，
「结构延后」的理由对它已经不再成立。`test_kit_gradio` 整组从跳过表移出。

**顺带治好一类伪红，也修正了 D-26 的边界。** CLI 帮助断言按**可见文本**匹配选项名
（`"--max-pages" in unstyle(output)`），rich 在 80 列终端会把选项名折行——同一个断言单跑红、进
完整套件绿。`tests/unittest/conftest.py` 因此加了一个 session 级 fixture 把 `COLUMNS` 钉到 200
并在结束后还原：终端宽度属于环境，不是被测行为。这解释了一件事：`test_kit_commands`（4 条）与
`test_kit_gradio_page_range`（2 条）**不是**「并行抖动」，是终端宽度；套件里剩下的真红只有
`test_kit_launch` 的 2 条（GPU 拓扑参数 + 端口竞态，属环境/竞态，不是进程隔离）。

**当前完整套件的真相（`-n 8`，按测试身份对照 HEAD）**：16 红 = 14 条 `test_url_source_security`
（D-27）+ 2 条 `test_kit_launch`。本轮改动新增红 0、消失红 0，但多跑 192 个测试
（6244 passed vs 6052，跳过 395→208）。下一个真实缺口是 D-27（已在下一节修掉）。

**量数之前先认 flake**：`test_kit_launch.py::test_supervise_stops_siblings_when_one_exits` 在 `-n 8`
负载下偶发（同一树两次套件跑一次 16 红一次 17 红，单跑 3/3 稳定通过）。所以套件红数在 16↔17 之间
抖动时先按**测试身份**比，不要按总数比——这条属 D-26 的竞态一类，不是本轮改动造成的。

## D-27：把上游的名字还给上游（URL 源取回与产物租约）

**先更正一条写错的诊断。** backlog 原先把 D-27 写成「WebUI 转换服务不认识 api-server 的
URL 源」。真实 `raise` 点在 `mineru/parser/api_server.py`，与 `kit/gradio/conversion_service.py`
无关，`_UrlSource` 也不是 WebUI 提交进来的——它是 Tasks 执行内核自己的源模型。诊断错位一次，
是因为错误信息里的 `Unknown source type` 在两个模块里形状相同。

**形状对照**（同一件事，上游一份、fork 两份）：

| | 上游 | fork（本轮之前） |
|---|---|---|
| 取回入口 | `_extract_bytes(source: _ExecutionSource, …, input_blobs=None)` | `_extract_bytes(source: FileSource, …)`——**占名、零生产调用方**、用裸 `httpx.AsyncClient` |
| 真实路径 | 同上 | `_extract_execution_bytes(source: _ExecutionSource, …)`——带 `UrlSourceTransport()` + `trust_env=False` + `follow_redirects=False` |
| 来源策略 | `_validate_source_policy(source: _ExecutionSource, *, allow_http_source)` | 同名被占给 jobs 富策略（`FileSource` + 三个必传 kwarg）；内核那份叫 `_validate_kernel_source_policy` |

上游把 `_StoredSource` / `_UrlSource` / `_ExecutionSource` / `_ExecutionRequest` 原样放在
api_server 里，fork 这四个一个没改；改的是**函数名字归谁**。上游派生的测试按上游的名字和
签名调用，于是命中空壳。

**为什么这不是「测试写错」**：那个空壳在 fork 里没有任何生产调用方，它唯一的实际作用是占用
上游的名字；而它取 URL 用裸客户端，不带 `UrlSourceTransport`、不关 `trust_env`、不显式关重定向。
**谁按上游语义调它，SSRF 的四道防护（解析后校验公网单播、按固定 IP 连接、不认代理环境变量、
不跟随重定向）整段绕过。** 真实路径一直是对的，所以生产没有洞；洞是留给下一个按上游语义写代码
的人的。这与上一轮修的 OpenAPI 组件名占用是同一类：fork 抢了上游的名字，只是方向相反。

**改法**：删掉空壳；`_extract_execution_bytes` → `_extract_bytes`（上游名与签名）；
`_validate_kernel_source_policy` → `_validate_source_policy`（上游名与语义）；fork 的 jobs／Tasks
提交面富策略另名 `_validate_public_source_policy`，三处调用点与 `task_backend` 的 import 同步，
**行为一字未改**。`test_tasks_kernel_seam.py` 的 `REQUIRED_FROM_API_SERVER` 随之改列富策略名，
并注明上游那个名字现在与上游同义。

**`create_file_for_output` 的 `job_id`**：上游用它表达「这份产物由某个 job 持有」——登记
`_job_output_pins` 并加一次引用计数，且在 `job_id` 非空时**不**写独立 `expires_at`（保留期由
job 的回收决定）。fork 的 `create_file_for_output_path` 早就有同一套 pin，缺的只是按字节写入
这条入口。补上后 fork 立场不变：读取路径不设保留期门（见 `get_file`），所以没有照抄上游
`job_id is None` 时写 `expires_at` 那半句。

**这一轮我自己引入过一次回归，值得记进规范。** 第一版把 `store_blob` 留在锁外，只把「登记记录
＋ pin」放进 `with self._lock`。于是出现「blob 已落盘、记录与 pin 还没登记」的窗口，并发的
`collect_expired` 把刚写入的产物当孤儿删掉，正在进行的下载读到空字节——
`test_resource_retention::test_gc_interleaves_with_blob_writes_and_downloads` 由绿转红，单跑
3/3 稳定。上游是整段持锁；改成整段持锁即恢复。**给既有函数补锁时，临界区要覆盖「落盘＋登记」
整段，只锁字典写等于没锁**；这条回归是靠完整套件的身份对照抓出来的，只跑目标文件会直接放过去。

**验收实测**：

- `test_url_source_security.py`：单跑与完整套件都是 14 红 → **0 红**，43 passed 不变。
- `test_resource_retention.py`：7 红 → 5 红，**无一条由绿转红**（余下 5 条见 D-29）。
- 完整套件 `-n 8` 按测试身份对照 HEAD：**HEAD 16 红 → 2 红**，**精确消失的正是那 14 条**，新增红
  **0**；剩下的 2 条是 HEAD 就有的 `test_kit_launch` 真红（GPU 拓扑参数、端口竞态，属 D-26 残留）。
- **`套件对照要按身份比，且新增红必须单跑复核定性`。** 改动树前两次套件跑各多出 1–3 条一次性红
  （`test_gradio_lifecycle::test_real_launch_queue_and_first_interrupt`、
  `test_kit_launch::test_supervise_stops_siblings_when_one_exits`、
  `test_runtime_ownership::test_owner_close_waits_for_document_and_allows_its_lazy_models`），
  三条在同一棵树上单跑全绿。本轮把它们定性时先写成「套件必须独占 CPU 跑」，**那条结论是错的**：
  这台开发机 1 分钟负载常驻就在 45–320 之间（编辑器、浏览器、Docker/VM 都在跑），独占前台跑也
  躲不掉。真实判据是「身份集合 + 对每条新增红单跑一次」——单跑绿的是负载 flake，单跑仍红的才是
  真红。这条已由 `scripts/ci/check_full_suite_identity.py` 固化，见下一节。

**残留**：`test_resource_retention` 那 5 条是 fork 保留期模型与上游的实质差异（租约读回退、
亚秒 TTL 边界、启动孤儿清理），不是名字漂移，登记为 D-29。

## D-26 结案：完整套件首次 0 红，并把「怎么算红」变成机器活

这一轮把完整套件里最后 2 条真红消掉，并把前面几轮靠人肉做的身份对照固化成门禁。到此
`tests/unittest` 在完整套件里 **0 红**（6261 passed / 208 skipped）。

**红 1：`test_kit_launch::test_pick_port_moves_past_a_busy_port`——真实启动器的端口探测 bug。**
`_port_is_free` 只用 `bind(("0.0.0.0", port))` 判断可用性。macOS/BSD 下，端口已被
`127.0.0.1:port` 占用时，绑 `0.0.0.0:port` **仍然成功**（实测带不带 `SO_REUSEADDR` 都一样，
所以「去掉 SO_REUSEADDR」不是解法）。探测因此把「已有人监听」报成可用，`pick_port` 会把两个
服务派到同一个端口，第二个起来就绑不上。修法是**两个信号都要看**：先 `connect` 探测
（直接回答「有没有人在监听」），再 bind 兜底（抓那种绑了但没监听的占用）。这条不是测试写错：
测试用 `127.0.0.1` 占端口是正当用法，错在探测只问了一半。

**红 2：`test_single_gpu_stays_the_default_topology`——断言随平台变红。**
引擎按平台解析（darwin/arm64 → `mlx`，ADR-0038），而 mlx 的 server 合法地不接受 vllm 的调度
参数，所以这条「默认拓扑」断言在 Mac 上必然取不到 `--data-parallel-size`。修法是**在测试里
显式钉 `--vlm-engine vllm`**，并补一条 `test_mlx_engine_omits_vllm_scheduling_flags` 把 mlx
分支的行为也钉住——否则「为什么必须钉引擎」这个理由只存在于注释里。

**新门禁 `scripts/ci/check_full_suite_identity.py`。** 它做两件此前只能靠人的事：

1. 按**测试身份**（`模块::用例`）与 `tests/unittest/full_suite_baseline.json` 比对，不按红数；
2. 对每条**新增红自动单跑一次**：单跑通过 → 报 `LOAD FLAKE` 但不算门禁失败；单跑仍红 →
   `NEW FAILURE`，门禁失败。新增转绿算 drift，提醒去缩短 conftest 跳过表里那条理由。

**基线里不写负载 flake。** 首轮 `--update` 把 `test_gradio_lifecycle::test_real_launch_queue_and_first_interrupt`
带进了基线（那条要真实拉起 Gradio、单跑就要 12–22 秒，负载一紧就超时）。已把它从基线里删掉：
**把 flake 写成预期红，等于给它发了永久通行证**。现在基线是空集合，这条 flake 只在文档里记名，
门禁每次靠单跑复核定性。它为什么对负载敏感（真实启动 + 队列重叠 + 20 秒等待上限）留作后续，
归 D-26 的同类竞态。

**已知负载 flake（单跑稳定绿，套件跑偶发）**：
`test_gradio_lifecycle::test_real_launch_queue_and_first_interrupt`、
`test_kit_launch::test_supervise_stops_siblings_when_one_exits`、
`test_runtime_ownership::test_owner_close_waits_for_document_and_allows_its_lazy_models`。

`test_file_parse_http::test_api_and_router_all_formats[router]` 与 `test_task_http` 的若干 `[router]` 变体
原先也在这张表里，**它不是 flake，是缺陷**：Router 提交链路把 router→worker 那一跳的传输层错误写成
任务终态 `failed`。已按 [D-30](#d-30router-提交链路把传输层抖动写成任务终态2026-11-13) 修掉。
本条此前写的「`upstream_unavailable` 来自健康探测超时」是**错的**：fixture 把
`worker_refresh_interval_seconds=0`，周期健康检查根本没开；那次 502 来自一次真实的上传请求，
见 D-30 的取证。

## 开发环境基线（会被误读成回归）

本 venv 此前相对 `pyproject.toml` 落后三处，2026-11-12 全部按**声明**补齐。在此之前任何
「跑一遍看看」的结论量的都是环境，不是代码——HEAD 那 597 条红里 481 条是第 1 项。

1. **DocVortex 的 Rust 原生扩展**未构建 → `RuntimeError: DocVortex 0.6 requires a compatible
   Rust native extension`。用**我们 fork 的 DocVortex**（`origin narrativeos/DocVortex`，
   `cb384b5` = merge `upstream/main` 0.6.21 ＋ block_id rebase）构建：
   `PYO3_PYTHON=<repo>/.venv/bin/python cargo build --release --locked -p docvortex-python`，
   再把 `target/release/lib_native.dylib` 拷成 `DocVortex/src/docvortex/_native.so`。
   配方要点：crate 的 lib 名就是 `_native`，PyO3 走 `abi3-py311`，所以 abi3 产物直接改名即可被
   editable 安装的源码树导入；`*.so` 在 DocVortex 的 `.gitignore` 里，不脏仓库。
   `_compute_backend._PROTOCOL_VERSION` 与 `native.PROTOCOL_VERSION` 都是 **45**，必须一致。
2. **`tinycss2>=1.5.1,<2`** 在 pyproject 里声明了但没装 → `mineru/kit/gradio/mhtml_preview.py`
   的 `import tinycss2` 直接失败（`test_kit_gradio_mhtml_preview` 11 条红）。`uv pip install
   --python .venv/bin/python 'tinycss2>=1.5.1,<2'` 后 11 条转绿。
3. **gradio 6.8.0** 低于声明的 `>=6.21,<7` → WebUI 命令入口的 `_require_gradio_dependencies`
   直接拒。升到 6.31.0（连带 gradio-client 2.7.2、新增 hf-gradio）后 `test_kit_commands` 5 条、
   `test_kit_gradio_page_range` 2 条、`test_kit_gradio` 22 条转绿。

补齐之后完整套件从 **534 红**降到 **16 红**，其中 14 条是 D-27、2 条是 `test_kit_launch`。

（此处结论在 D-28 修复轮被修正：当时把另外 8 条 `test_kit_commands`／`test_kit_gradio_page_range` 说成「D-26 的并行抖动」，实测它们其实是**终端宽度**造成的伪红——完整套件里它们一直是绿的。见上一节。）

**教训记在这里**：跳过表里的「环境」理由必须能被消掉。三项都消掉之后才第一次看见真实红集合，
而它翻出了一条此前谁都不知道的缺陷——`mineru-kit webui` 的真实启动路径必然 `TypeError`
（`launch_webui` 转发 `launch_gradio` 不接受的三个关键字），因为唯一覆盖它的测试 mock 了
`launch_gradio`。详见 backlog 的 D-28（已修）。


## 复核开关

延后清单是长期状态，长期状态必须能被重新数一遍，否则差异会在没人看的时候自己长大。两个开关：

- `MINERU_PARITY_PROBE=1`：只放开 Tasks 面那几个文件，由 `scripts/ci/check_tasks_parity.py`
  按**测试身份**与 `tests/unittest/parity_baseline.json` 比对，出现新增失败或新增转绿都算 drift。
- `MINERU_SYNC_PROBE=1`（`tests/unittest/conftest.py` 的 `SYNC_PROBE_ENV`）：把
  `collect_ignore` 与 `SYNC_DEFERRED_SKIPS` **两张表整体失效**，所有延后文件照常收集。
  收口一条差异之后用它跑一遍，绿了才从表里删；表旁的理由要跟着改写成「为什么今天还成立」。

```bash
MINERU_SYNC_PROBE=1 .venv/bin/python -m pytest tests/unittest/<那些文件> -q --no-cov
.venv/bin/python scripts/ci/check_tasks_parity.py --update   # Tasks 面基线随之重写
```

## 一处需要修正的历史表述

`test_task_api.py:234` / `:1151` 这类断言的来源是**上游测试文件**，它们要求
`GET /v1/parse/jobs/{job_id}`、`GET /v1/files` 返回 404。此前几轮我把它叙述成「上游删了 jobs 面」，
这不精确：上游删的是**轮询路由**，jobs 的创建与内部存储仍在。fork 的差异因此更准确的描述是
「实现被换成投影 + 轮询路由被保留」，而不是「fork 多保留了一整个上游没有的面」。

## 如何在本 venv 里跑真 upstream 代码做对照

需要判断「fork 改出来的还是 upstream 就这样」时，不必新建虚拟环境：

```bash
rm -rf /tmp/up417 && mkdir -p /tmp/up417
git archive fe086b3a | tar -x -C /tmp/up417        # fe086b3a == 真 4.1.7
VLLM_USE_FLASHINFER_SAMPLER=0 PYTHONPATH=/tmp/up417 .venv/bin/python scripts/probe_upstream_loss.py <pdf> --pages 11-30
```

三个必需条件，缺一个就跑到 fork 的代码或者 VLM 起不来：

1. **剔掉 editable finder**：脚本里先
   `sys.meta_path = [f for f in sys.meta_path if type(f).__name__ != "_EditableFinder"]`，
   否则 `import mineru` 仍命中 fork 的可编辑安装。
2. **cwd 必须是仓库根**：vLLM 与 DocVortex 子进程都依赖仓库根。
3. **`VLLM_USE_FLASHINFER_SAMPLER=0`**：fork 在 `model/runtime/cuda_toolkit.py` 里自动设置，
   upstream 没有这一步；不设时 flashinfer 会走 JIT 并因环境里没有 `ninja` 直接崩
   （`FileNotFoundError: 'ninja'`）。这类「fork 顺手加固的环境差异」本身也是对照时要对齐的项。

## DocVortex 同步方式：fork main merge 上游 main

fork 的 `main` = 上游 `main` 的 merge + `block_id` 补丁，MinerU 的 git pin 跟 `main` 的提交。上游发版后的动作只有三步：`git merge upstream/main`（`version.py` 冲突取上游）→ 抬 pin → `scripts/ci/check_docvortex_patch.py` + 两侧套件。不 force-push、不逐版 cherry-pick；历史里的 `sync/v0.6.21-block-id` 是当年的 cherry-pick 分支，已被 merge 进 main，保留作历史。

## DocVortex 0.6.16 → 0.6.21 的行为跟随（D-16）

抬 pin 时必须逐条确认的上游变更，都已落在 MinerU 侧：

| 上游变更 | 新语义 | MinerU 跟随 |
| --- | --- | --- |
| 视觉素材裁剪对空/非法几何 | 从静默跳过改成抛 `ValueError` | `mineru/backend/analysis/pdf/visual_crops.py`：整批失败→摘出退化块→重试→原位放回；块内容保留，只是没有配图，并留事实性告警 |
| 跨页单元格接行（`5b71188`） | 空首格不再占位，行单元格数会变 | 测试期望改为 `["H1","H2"], ["A B","X"], ["Y"]` |
| 装了 `onnxruntime-ep-webgpu` | 校准前多一次 adapter 探测子进程 | 测试定位「带请求 JSON 的那次调用」，不再取「最后一次调用」 |

另注：0.6.16+ 会把 pypdfium2 解析到 5.15.x，仍在 `>=5.10.1,<6` 范围内，无需改 pin。

## D-13 存量复核：一个坏掉的复核开关与四条真实差异（2026-11-12）

D-13 的验收是「逐个删除 `tests/unittest/conftest.py` 里 D1 的 skip／ignore 条目并全绿」。这一轮
数存量的时候，先发现的是**量具坏了**，不是差异。

### 复核开关只对一半的表生效

`MINERU_SYNC_PROBE=1` 的声明是「把两张延后清单**整体放开来跑**」，但实现里它只放开了
`PARITY_PROBE_MODULES` 那六个 Tasks 面文件；`SYNC_DEFERRED_SKIPS` 里其余模块在开关打开时**仍然
整片报 skipped**。于是上一轮写下的「`test_api_server_logging`／`test_api_offline_docs`／
`test_hardware_recommendation` 单文件跑全绿，只有完整套件跑红」这句诊断，测量的时候三个文件
一条都没跑过——skipped 被读成了绿。开关本身已修（两个探测开关的作用域分开），修完第一次实测：
**21／2／1 条红，在单文件里就是红的**，与并行套件无关，也就不是「测试隔离缺失」。

教训：**复核开关必须能用一条命令自证它放开了什么**。否则「我实测过了」这句话可以整段是假的，
而且比没测过更糟——它带着实测的口气。

### 四条真实差异

1. **`--log-level` 越界改全局日志**（`test_api_server_logging` 21 红 → 0）。模块入口
   `mineru.parser.api_server:main` 把 CLI 级别灌进 `configure_global_log_level(log_level)`，
   于是 `--log-level` 连带改掉模型日志的 Loguru sink。fork 自己的
   `docs/next/cli/mineru-kit-api-server.md`「服务日志级别」写的是「该参数**仅**控制服务侧日志，
   Loguru 默认 sink 始终跟随全局 `log.level`」，kit 入口 `mineru/kit/commands/api_server.py` 也
   早就是上游形（`configure_global_log_level()` 不带参数）。两个入口同一参数两种语义，代码还留着
   一句与文档相反的 help 文本。改回上游形：全局级取全局配置，服务级取 `log_level or 全局级`。
2. **离线文档整段没接线**（`test_api_offline_docs` 2 红 → 1 条立场）。`create_app` 用裸
   `FastAPI(...)`，`/docs` 因此是 FastAPI 自带的 CDN 版页面，`/docs/assets/*` 404——而
   `docs/zh/usage/http_api.md` 明写「JS/CSS/图标位于 `/docs/assets` 下并来自安装包」。
   `fastapi-offline` 在 `pyproject.toml` 里是**声明依赖**却与 DocVortex 扩展不同：这里连装都没装。
   按上游 `mineru/parser/api_server.py:1928-1985` 落地 `FastAPIOffline(static_url="/docs/assets/vendor")`
   ＋四个文档路由（Swagger／ReDoc／替换 ReDoc 硬编码 CDN 图标的脚本／OAuth 回调）。
3. **`root_path` 没从判据里剥掉**（同一文件的 401）。`_auth_middleware` 与所有
   `_error_response_for_path(...)` 都用 `request.url.path`。Starlette 只在**路由匹配**时剥
   `root_path`，`url.path` 里前缀还在，于是反代前缀部署下 `/mineru/docs` 不再命中公开前缀——
   公开文档页平白 401；同一处判据还管错误体选形，`/mineru/v1/parse/jobs` 会被当成 Tasks 面，
   错误体少一个 `type`，Router 的转发口把它判成无效上游响应，401 变 502（就是此前那串问题的
   前缀版本）。新增 `_route_path(request)`，七处判据统一走它；文档页另用 `_route_root(request)`
   拼资源 URL，与上游同形。
4. **OpenAPI 不声明 bearer scheme**（同一文件的 `securitySchemes` KeyError）。fork 用中间件执行
   鉴权，于是 OpenAPI 里没有 `securitySchemes`，`/docs` 里没有 Authorize 按钮，用户没法在文档里
   试任何需要 key 的端点。上游用 app 级 `Depends(HTTPBearer(auto_error=False, ...))` **声明**它。
   声明与执行分离着落地：契约按上游声明，拒绝行为仍由中间件决定，`auto_error=False` 保证这个
   依赖不改变任何判定。

### 一条被写歪的立场——以及它歪了两层

`test_hardware_recommendation` 那 1 条原先记成「ADR-0024：fork 的 standard 上限含 advanced」。
实测两边**推荐**都是 `flash,basic,standard`；差异在 `/v1/tiers` 报的是**上限映射**而不是推荐集合
——fork 的 `TIERS_BY_SERVER_TIER["standard"]` 含 advanced。测试用一个变量同时断「推荐上限」和
「API 开放集合」，就把一个真 bug 显示成了立场。断言据此拆成两个变量——这一步是对的，但当时给
它配的**结论是错的**：那不是什么 fork 立场。`mineru/types.py` 把 standard 上限开成含 advanced，
同时违反 fork 自己的 ADR-0017（「Standard 上限不再隐含 Advanced」）与现行
`docs/next/cli/mineru-kit-api-server.md` §3 的表格（`--tier standard` → 公开
`flash`、`basic`、`standard`）；引入它的 commit `02b899ed` 理由是「上游把映射缩了，`/v1/tiers`
少公告一档」，量的其实是**推荐集合**而不是**上限展开**，两件事被当成一件。映射已按文档收口为
三档，与上游同形；需要 advanced 时显式用 advanced 上限。

教训有两条：**「立场」不是跳过表的合法终态**，而且**写成立场前先查 fork 自己的文档怎么说**——
文档与代码矛盾时，先假设其中一边写错了，而不是先假设代码代表某个未记录的立场。

### 存量与验收

- 移出两张表：`test_api_offline_docs`、`test_api_server_logging`、`test_hardware_recommendation`、
  `test_task_http`（后者实测 60 passed，原先记的两条 WebUI 状态面板差异已不存在）。四文件常规
  合跑 **169 passed / 0 failed**。
- 完整套件身份门禁：**failing 0（基线 0）、passing 6260 → 6430、skipped 208 → 99、no drift**；
  跑完时 1 分钟负载 142.6，没有需要单跑复核的新增红。
- 跳过表从 8 个模块缩到 4 个。仍红的两项：`test_parser_api_contract` **69 条**（整份文件比上游旧：
  `api_server.JobStore` 8、`mineru_config` 4、`MinerUApiParser` 的私有方法 16、
  `include_model_output` 7、`OutputFileRef`／`_parse_result_from_job` 13 处引用等——旧说明写成
  「一处 import」正是因为开关把整片 skip 掉了）；`test_server_tiers` 16 红且单跑会挂在真实 ONNX
  设备选型上，启用前需要隔离设备选型的 fixture。`test_task_api` 4 条与 `test_task_split_responses`
  2 条是 D1-a 立场，按立场保留。
- 中途曾在跳过表外的文件里改了两处测试，发现同一文件还有 10 处引用同一个已删除的辅助——
  改一半会留下 lint 红，已整体回退，整份文件的重构留给它自己那一轮。

### D1-a 立场项：立场要写成断言，不能写成红（同日续）

跳过表里最后两条「立场」项（`test_task_api` 4 条、`test_task_split_responses` 2 条）记的是
「上游要求这些路由 404」。按 D1-a，jobs 面作为长期只读投影保留，为绿删表面正好违背已定立场——
所以**该修的是断言，不是表面**。逐条实测后落地：

- `GET /v1/parse/jobs/{task_id}`：api-server 侧从「断 404」改成断**投影一致性**（`job_id == task_id`
  且状态与 Tasks 一致）。这才是 D1-a 真正承诺的东西——状态只有一份；只断「路由存在」会把第二个
  状态机放过来。
- `GET /v1/files` 与 `DELETE /v1/files/{id}`：api-server 侧断存在且形状正确（列表键集
  `{object,data,first_id,last_id,has_more}`；删除回执 `{id,object,deleted}`）。
- 路由与 OpenAPI 的存在性按**入口分侧**：`/v1/uploads*`、`/v1/parse/jobs*`、全局文件枚举只在
  api-server 上暴露，**Router 面与上游同形**（D-14）。这些测试的 `service` fixture 同时跑
  api／router 两侧，旧断言却把 api-server 的形状套到两侧——router 侧此前一直是靠「上游也没这些
  路由」蒙绿的。
- 实测纠正一处旧诊断：`DELETE /v1/files/{id}` 对已上传文件返回 **200 并真的删掉** `result_url`
  指向的那条记录（删后元数据与下载都 404），不是「路由存在但拒绝」。Router 侧才是 405。
- 文档同步：`docs/{zh,en}/usage/http_api.md` 的保留面清单补上 `DELETE /v1/files/{file_id}`，
  并写明这些保留面只在 API Server 暴露。

验收：两文件常规模式 **131 passed／0 failed**；Tasks parity 门禁基线从 6 failing 改写为
**0 failing／243 passing**，复跑 no drift；完整套件身份门禁 **no new red**（1 条
`test_kit_gradio_document_io[range]` 单跑通过＝负载 flake，跑完时 1 分钟负载 200）。
**跳过表从 4 个模块缩到 2 个**：只剩 `test_parser_api_contract`（69 红，整份按上游对齐）与
`test_server_tiers`（16 红＋真实 ONNX 设备选型，需隔离 fixture）。

教训：**「立场」不是跳过表的合法终态**。立场要落成断言——哪一侧、什么形状、和上游差在哪；
留在表里只会让下一轮把它当成「已知红」再抄一遍。

### test_server_tiers：旧开关残留与两处入口不一致（同日续）

`test_server_tiers` 的 16 红加一次挂死，两条旧诊断（「需要设备选型 fixture」「`create_app` 不碰
设备」）都不成立：整文件跑完只用 7 秒，红的是**表面**，挂的是**测试自己把服务起了起来**。

1. **ADR-0017 已移除的开关还在独立模块入口上**。`mineru/parser/api_server.py` 的 CLI 仍带
   `--no-flash` / `--no-advanced`，`create_app` 仍收 `tier=` / `no_flash=` / `no_advanced=`，并
   把它们公告成 `state.flash_enabled`。同一件事在三处口径不一致：ADR-0017 写「均直接移除」，
   `docs/next/cli/mineru-kit-api-server.md` 写「均不接受，也不保留别名」，`mineru-kit api-server`
   入口确实没有——只有 `python -m mineru.parser.api_server` 这条有。测试
   `test_removed_cli_options` 用 `CliRunner().invoke(api_server.main, ["--no-flash"])` 断「No such
   option」，选项存在时它不报错而是**真的启动 uvicorn**，于是整份文件挂死。这就是那 600s 不退出
   的全部原因，与 ONNX 设备选型无关。三处一并删掉，档位只由 `tiers=` / `--tier` 表达。
2. **默认档公告与 Tasks 内核不同形**。`create_app` 用 `select_default_quality_tier`（只含
   standard/basic）算 `state.default_tier`，而 `mineru/tasks/service.resolve_task_tier`、Gradio
   与上游都用 `select_default_task_tier`（`standard → basic → flash → advanced`），CLI 文档 §3
   的表格也按后者写。结果是只开放 flash 或 advanced 的服务把默认档公告成 `None`：同一个 PDF
   不带 `tier` 打到 Tasks 面得 `flash`，打到 Jobs 投影面得 503。改回 task 顺序后两个面一致。
3. **Jobs 面的轻量归一被挂在错误的前提上**。旧分支是「默认档为 `None` 时才把全轻量输入归一到
   flash」，而 `resolve_task_tier` 是无条件先归一。按 ADR-0024（轻量输入不得产生 basic/standard
   缓存）这条归一不该有前提，顺序改成与内核同形。

这三条都不是 fork 立场：第 1 条被 fork 自己的 ADR 与 CLI 文档否掉，第 2、3 条是同一产品里两个
入口各写一份规则，与昨天 `--log-level` 那一类完全同形。

验收：`test_server_tiers` **65 passed／0 failed**（不再挂），`test_hardware_recommendation`
**78 passed**；Tasks parity 门禁 **0 failing／243 passing、no drift**；完整套件身份门禁见下。
**跳过表从 2 个模块缩到 1 个**：只剩 `test_parser_api_contract`（69 红，整份按上游对齐）。

教训：**「测试跑不完」优先当成测试自己的问题去查**。一次挂死先怀疑用例里有没有真的起了进程，
而不是先给被测代码安一个「它会碰硬件」的解释——后者写进跳过表后，下一轮就会照着去写一个用不上的
fixture。

## D-13 收尾：`test_parser_api_contract` 按 fork 当前契约对齐（2026-11-12）

跳过表里的最后一项收口，**115 passed／0 failed**，D-13 不再有由跳过表承载的剩余项。

### 旧说明为什么误导

表里写的是「69 条红，整份文件比上游旧」。实测这份文件**连收集都过不去**——模块级引用了已删除的
`_parse_result_from_job`，于是整份被 skip，69 这个数字来自更早一轮。修好 import 后真实红数是 95。
**被 skip 的文件不是「已知差异」，是「未知」**；这一条与上一节同一个教训。

### 为什么不能整份换成上游版本

fork 版 130 个顶层用例，上游 64 个，58 个同名。fork-only 的那 76 个里多数是真实存在的 fork 面
（`/v1/models` 报真实模型名而不是虚拟 id、`state.language`／`state.effort`、jobs 专属产物槽位、
翻译与版面扩展），整份照抄上游会把它们一起删掉。所以收口口径是**按 fork 当前实现逐条改写**，
不是「对齐上游」也不是补兼容别名。

### 分桶与去向

| 旧引用 | 当前契约 | 处置 |
| --- | --- | --- |
| `create_app(tier=／no_flash=／no_advanced=)` | `create_app(tiers=(...))` | 69 处迁移；CLI 侧断 `--no-flash`／`--no-advanced` **被拒**（`No such option`），不再断「接受并忽略」 |
| `api_server.JobStore` / `_run_job` / `rec.files[0]` | `ExecutionStore` / `_run_execution` / `rec.output_files`、`rec.request.tier`、`rec.actual_tier` | 8 个用例改走执行内核，构造方式与 `test_tasks_execution_kernel.py` 同形 |
| `MinerUApiParser._build_payload`／`_poll`／`_do_parse`／`_parse_result_from_job` | `MinerUApiParser._payload` / `_parse_result_from_zip_bytes` | 22 条旧 Uploads/Jobs 客户端用例**删除**——`test_tasks_sdk.py` 开头即声明替代这些场景，逐条核对确已覆盖 |
| `app.state.tier`／`backend`／`effort`／`flash_enabled` | `model_tier`／`default_tier`／`tiers`／`tier_runtime_options[tier].effort` | 断言改读现面；能力由档位集合表达，不再有布尔开关 |
| `ParseResult(_model_output=…)`、zip 里的 `model_output.json` | `ParseResult` 只有 `middle_json`；自包含 zip 落 `markdown.md`／`middle_json.json`／`structured_content.json` 与素材 | 三条用例合成一条，钉当前 zip 形状并显式断 `model_output.json` **不在**其中（与 `test_task_outputs.py` 同向） |
| `include_model_output`、`mineru_config`、`HYBRID_EFFORT_CHOICES`、`as_kwargs()` | `get_config().model`、`.effort` | 按现符号修正；`include_model_output` 两侧代码里都不存在，相关用例删除 |

### 顺带确认的产品事实（不是测试改动）

- **轻量输入的档位归一在无条件生效**：`_run_execution` 用 `batch_effective_parse_tier(req.tier, suffix)`，
  全轻量输入即使请求 `standard` 也按 ADR-0024 以 flash 执行，而 `rec.request.tier` 保持请求值。
- **未捕获异常的错误信封不带 `type`**：只有 `{code, message}`；jobs 投影补 `type` 是另一条路径。
- **预加载失败的错误码是 `model_preload_device_unavailable`**，`_preload_server_models(tier, *, vlm_config=None)`
  不收 `language`（与上游同形，见上一节）。
- **`TIERS_BY_SERVER_TIER["standard"]` 不含 advanced**，与上一节按 ADR-0017／CLI 文档收口的映射一致。

### 一处自伤，记录以免重犯

批量把服务端 `create_app(..., tier=)` 迁到 `tiers=` 的正则**同时命中了客户端**
`MinerUApiParser(..., tier=)`——那是仍然合法的构造参数。已按 HEAD 精确还原 37 处。
**跨符号面的批量改写必须先按接收者分类**，否则会把一处迁移做成两处破坏。

验收：`test_parser_api_contract` **115 passed／0 failed**；与 `test_api_jobs_contract_snapshot`／
`test_native_server_contract`／`test_parser_api_status` 合跑 **171 passed**；Tasks parity
**0 failing／243 passing、no drift**；完整套件身份门禁见下。跳过表从 2 个模块缩到 1 个
（`test_resource_retention`，D-29）。



## D-15：WebUI／Gradio 的对齐模式与一处归因更正（2026-11-12）

设计说明见 [ADR-0044](./decisions/0044-webui-gradio-alignment-mode.md)。这一节的重点不是「对齐了什么」，
而是**D-15 的目标从来没有存在过**。

### 归因更正

`ADR-0039` D3 与 backlog D-15 都写着「webui／gradio 采用上游 `mineru.cli.gradio_app` 结构」。核上游树：

| 上游提交 | 日期 | 事实 |
| --- | --- | --- |
| `34e5d2ff` | 2025-06-26 | 加入 `mineru/cli/gradio_app.py` |
| `d7437694` | 2026-06-17 | `feat: add mineru-kit`——该文件被删除 |
| `da5c6e01` | 2026-09-04 | Gradio 界面落进 `mineru/kit/gradio/` |

上游当前树里没有这个文件，入口是 `mineru/kit/commands/webui.py` + `mineru/kit/gradio/app.py:launch_gradio`，
与 fork 同一形状。这条延后项在写下之后就被上游自己消化了，只是没人回头改记录。

### 两侧现状（HEAD vs `upstream/master`）

- 上游领先 fork 的 `mineru/kit/gradio` + `commands/webui.py` 提交数：**0**。
- 同名 Python 文件多数逐字节一致，差异 6 处：`commands/webui.py`（71+/31−）、`gradio/app.py`（24+）、
  `gradio/i18n.py`（5+）、`client.py`（3/3）、`conversion_service.py`（2/2），其余为 0。
- `launch_gradio` 的 13 个关键字与上游逐项一致；`test_kit_gradio*` 两侧各 32 个且文件名集合相同；
  `docs/next/cli/mineru-kit-webui.md` 与上游一致；`conftest.py` 已无 gradio／webui 跳过条目。

### fork 的 WebUI 增量（记录分歧，不写成上游行为）

- **许可署名**：`app.py:_render_attribution()` + `gradio_header.html` 的 API 文档链接占位 + fork 独有
  `gradio_app.css`（313 行）。这是许可附加条款第 2 条的要求，由 `test_licensing_compliance.py` 守着。
- ~~队列 UI 桥接~~ —— **复核后删除，不算 fork 增量**：见下方「队列桥接是死码」。
- **可调用入口**：`launch_webui()`（`__all__` 已导出）。上游只有 `webui_cmd`，CLI 内联全部逻辑。
- **类型收敛**：`ocr_mode` 用共享 `mineru.types.OcrMode`，不是内联 `Literal["auto","txt","ocr"]`。

### observer 自观察：不存在循环

两侧守卫相同——`refreshPending` 同帧合并、rAF 内 `disconnect()` → 刷新 → 重新 `observe()` 的自写入隔离、
`[data-mineru-local-timer], [data-mineru-local-animation], [data-mineru-page-live]` 的本地节点过滤。
fork 与上游的唯一区别是刷新路径里少了那行 `statusTimer.sync()`：计时认领改由 `gradio_conversion.js` 的
`begin`（`showPreparing()`）与 `gradio_status_timer.js:render()` 的 `isConnected === false` 分支承担。
少一处会写 `data-mineru-local-timer` 的来源，循环风险更低。这一项**不改代码**，改由
`test_kit_gradio_status_timer.cjs` 钉住两条形状：observer 驱动的刷新路径内 `sync()` 调用数为 0；
`gradio_*.js` 中 `sync()` 的调用点只有 `render()` 的失联分支。

### 队列桥接是死码，不是 fork 立场

`gradio_app.js` 的点击分派里有一条 `.mineru-queue-action` 分支，把 `action:task_id` 写进
`mineru-queue-action-input`。它看起来像 fork 的队列界面接线，实际三头都不通：

- `.mineru-queue-*` 的 16 个类名在 `mineru/**/*.py` 里**零生产者**——`mineru-queue` 只命中一次，
  是 `kit/gradio/status.py:121` 的 `data-mineru-queue-key`，与这套界面无关。
- `mineru-queue-action-input` 组件不存在；`.mineru-hidden-input`（配套的全息隐藏输入框样式）同样没有生产者。
- JS 分支永不命中，CSS 的 309 行样式样式化不存在的元素。

来源是 `23f6f390`（2026-06-25）与 `b513fd29`（2026-06-29）那套「Redis 队列服务 + 外部 FastAPI +
Docker Compose」架构。树里已无 compose 文件，`mineru/` 也不依赖 redis——**架构退了，界面尾巴留着**。

它还顶掉了上游的 `.mineru-convert-button` → `showPreparing()` 分支。核对上游
`gradio_conversion.js:35`：那里也调 `showPreparing()`，fork 同一行也在。所以这不是行为回退，
只是少了一条冗余触发路径。

处理：JS 分支换回上游形状，CSS 清掉 309 行，缓存版本号抬到 `v11-page-gestures-project-bilingual-preview`。
删完 `gradio_app.js` 与上游只差 2 行——版本号后缀，以及刷新路径里那行 `statusTimer.sync()`。
新增 `tests/unittest/test_kit_gradio_stylesheet.py` 把这类债变成静态门禁：样式选择器必须有生产者；
挂账名单（4 条整页外壳与结果区选择器，生产者在旧版 `mineru/cli/gradio_app.py` 装配重构中丢失）
只允许缩短；退役的队列选择器不允许回来。


### 验收

`test_kit_gradio_status_timer.cjs` 原先由 `test_kit_gradio_i18n.py` 里一条引用 ADR-0039 D3 的
`@pytest.mark.skip` 挡着——那才是 D-15 在测试层的延后标记（`conftest.py` 的跳过表里从来没有 gradio 条目）。
复核结论是「不循环」，因此删掉该 skip 并补上三条形状断言（刷新路径不调用 `sync()`、`gradio_app.js` 不引用
认领、认领入口与唯一调用点仍在），`test_kit_gradio_i18n.py` **7 passed／0 skipped**。
文档四处更正与 ADR-0044 入库。同轮删掉队列桥接死码后：Gradio 全簇 **539 passed**，
`test_kit_gradio_stylesheet.py` **3 passed**，`gradio_app.js` 与上游只差 2 行。产品代码里的 Python 侧零改动。
遗留见 ADR-0044「遗留」。


## D-29：资源保留期——三处实质差异，和两条记错的诊断（2026-11-13）

挂账把 `test_resource_retention` 的 5 条红归成「fork 的保留期模型与上游实质不同」，并列出三桶：
排队输入租约、亚秒 TTL 边界、启动孤儿清理。**逐条读到断言行和调用点后，其中两桶定性是错的**，
而且错的方向都一样：把实现缺陷写成了产品立场。

### 先把「当前行为」读出来，而不是猜

保留期时钟在这个树里有三条，都不是「文件创建时刻」：

1. **jobs HTTP 面**：`_create_execution` 建记录后立刻 `rec.retention_held = True`，完成回调因此跳过
   finalize；时钟由父 Task 的监控协程启动——`tasks/service.py` 的 `_monitor` 等所有子文件清理完、
   再等结果租约 `lease_expires_at` 到期，才取 `finished = time.time()` 逐文件 `release_result` →
   `ExecutionStore.release_task_result` → `FileStore.finalize_outputs`。起算点是「父任务完成资源清理」，
   与 `docs/next/api/files.md:85` 写的那句一致。
2. **没有父 Task 的记录**（`retention_held=False`）：完成回调里就地 `retention_epoch = time.time()` 并
   finalize，起算点是解析任务结束时刻。
3. **上传窗口是另一个时钟**：`register_source_file` / `create_upload` 写的 `expires_at` 是视图有效期，
   排队期间就会到点，与结果保留期无关。`get_file` 的过期门因此**只设在 `parse_output`** 上。

排队输入的钉也一直在：`ExecutionStore.create` 建记录时就 `acquire_inputs([file_id])` 把 sha 计进
`_pins`；`_extract_bytes` **先查 `input_blobs`**，命中直接 `read_blob(sha)`，不碰文件视图。挂账说的
「fork 未把该 file_id 记进租约表，落回 `get_file` 得 404」在代码里找不到对应——那两条红的真实成因是
**异常类身份**：仓库里有两份同名 `ApiServerError`（`mineru/tasks/errors.py` 与
`mineru/parser/api_errors.py`），上游派生测试按上游形捕获 tasks 那份，FileStore 抛的是 parser 那份，
`pytest.raises` 直接漏。而 `parser/api_errors.py` 自己的注释写着「**错误类必须只有一个**，否则
exception_handler 的匹配会漏掉一半，错误直接变成 500」——这条不变量被它所在的模块自己违反了。

### 顺着调用点挖出来的四处静默漂移

- **`FileStore.collect_expired` 在生产里零调用方**。全仓 `collect_expired` 的调用点是
  `tasks/service.py`（TaskStore 自己的记录）、`tasks/journal.py`、`kit/router/app.py`（Router 自己的
  `SourceFileStore`）、`api_server.py` 里 ExecutionStore 自己的元数据——**没有一处是 FileStore**。
  单进程 API Server 长跑时 `_files` 与 `blobs/` 只增不减；对外看不出来（读路径有门），磁盘和内存不这么看。
- **目录独占从来没有**。上游在 lifespan 里 `claim_directory()` → 启动 `collect_expired()` → 每
  `RETENTION_SCAN_INTERVAL_SECONDS`（300 秒）扫一次 → finally 里 `release_directory()`。fork 的
  `_lifespan` 四样都没有，`already owned` 在 `mineru/` 里零命中。元数据只在进程内存里，两个进程共用
  同一 `upload_dir` 时，一方的清理会把另一方在用的字节当孤儿删掉。
- **文件存储从未拿到配置的保留期**：`create_app` 里 `FileStore(_upload_dir)` 不传参，拿构造默认值
  86400；解析出的 `retention` 只给 ExecutionStore／TaskStore／journal。更糟的是 API Server 从不调
  `resolve_retention_seconds`，所以 `MINERU_API_RETENTION_SECONDS` 在这个入口**从来没被读过**——
  而 `docs/next/api/files.md:83` 与 CLI 文档早已把「显式参数优先于环境变量、每 300 秒扫描」写成承诺。
- **出口取整方向反了**：`_make_file_object` 用 `int()` 向下取整，上游用 `math.ceil`。当初是为了绕开
  strict 模型的 float→int 报错，代价是公告的到期时刻最多比内部早一秒，短保留期下等于悄悄缩短结果有效期。

### 处理

- 错误类合一：`parser/api_errors.ApiServerError` 改为 `mineru.tasks.errors.ApiServerError` 的别名，
  两个 exception_handler 收成一个，detail 带不带 `type` 都在出口按 surface 选形态。Tasks 面的载荷
  经 `_task_error_detail` 收成上游形状，`type` 不会从 jobs 面漏进 Tasks 面。
- 取整改 `math.ceil`，与上游同形，同时保住当初那个 strict 模型修复。
- 补上游那套回收：`claim_directory`／`release_directory`、启动一次性清扫、`retention_seconds` 非零时
  每 300 秒的 `mineru-api-retention` 循环；`retention` 在 `create_app` 里解析一次，同时落到文件存储与
  执行存储。
- 测试层：`test_resource_retention.py` 补三条 fork 回归门——保留期配置要落到 `file_store`（含环境变量
  路径）、回收循环只在保留期非零时启动、错误类只有一份。跳过表里的 `test_resource_retention.py` 已删。

### 教训

**按红名分桶不等于按断言读因**。「保留期模型差异」这种定性如果停在测试名层面，就会把「异常类被分成
两份」和「取整方向反了」写成需要产品决策的立场分歧，白等一轮决策。**红要读到断言行和调用点才算定性**。

另一条：**文档已承诺的行为不等于代码已实现**。`api/files.md` 那句「每 300 秒扫描」把这条债照出来了——
如果只把文档当说明读，`collect_expired` 没人调这种事可以一直躺着。

### 验收

- `test_resource_retention.py`：5 红 → **0 红**，**22 passed**（19 条原有 + 3 条新增门），**无一条由绿转红**。
- api／tasks／router／jobs 簇（46 个文件同进程）：**1207 passed**；首轮出现的 2 条 `[router]` 红在同一棵
  树上重跑同一簇为 **0 红**，单跑亦绿，按负载 flake 定性。
- 完整套件 `-n 8` 身份门禁：跳过表缩短前后各跑一次，两次均 **failing 0**、**no drift**。
- `ruff format`／`ruff check` 对改动的三个产品文件与两个测试文件全绿。

## D-30：Router 提交链路把传输层抖动写成任务终态（2026-11-13）

D-29 收尾时留下一条「对负载敏感」的红：`test_file_parse_http::test_api_and_router_all_formats[router]`
一类，只在完整套件里偶发，单跑稳定绿。身份门禁脚本每次都在日志里留一句「仍要单独看它为什么对负载
敏感」。这一项把那句话结账了，结论是：**它不是负载 flake，是一个真实缺陷，负载只是把它撞出来**。

### 现象

红只出现在 `[router]` 变体，两条失败现场都带同一个载荷：

```
{"status":"failed", "error":{"code":"upstream_unavailable","message":"Upstream remote-2 is unavailable",
 "upstream_status":null}}
```

`upstream_status` 是 `null` 说明这不是 HTTP 响应码，而是**任务内部的 file-level error**——Router 自己
把这条错误写进了任务快照。`test_task_http` 那条红同样落在 `[router]`。

### 先排除两个想当然的假设

- **keep-alive 复用竞态**：httpx 默认 `keepalive_expiry=5.0s` 与 uvicorn 默认 `timeout_keep_alive=5s`
  相等，看着像教科书式的踩空。第一版探针在 4.90–5.25s 空闲上扫 8 次，0 命中——但窗口是毫秒级，
  8 个采样**功率不够**，不算否证。第二版把两边同时缩到 1s、按 1ms 步进扫 41 次（窗口相对放大 5 倍），
  相等组与缩短组仍 **0/41**。httpx 在取连接时会先按 `keepalive_expiry` 清理，所以这条路径基本自保护。
  假设排除。
- **临时端口耗尽**（macOS 只有 49152–65535，约 16k）：簇跑期间实测 TIME_WAIT 峰值 687，离上限两个
  数量级。假设排除。

### 取证

Router 把传输层异常直接吞成 502，服务端**一行记录都不留**——这本身是缺陷：线上出现同样的 502 时，
无法区分「节点没监听」「连接被中途关闭」「连接数打满」。先在 `mineru/kit/router/proxy.py` 的两个
映射点补上 `worker_id + method + path + 异常类 + 异常文本` 的 warning，然后用假 transport 把这一跳
固定打挂一次，得到确定性现场（1.6 秒，不需要负载）：

```
Router upstream request failed: worker=remote-1 PUT /v1/tasks/job_…/uploads/file-… -> 502 ConnectError
```

### 机制

`mineru/kit/router/tasks.py` 的提交流水线在 `finally` 里对**任何**失败一视同仁：取消远端任务、把路由
快照写成 `status="failed"`。于是 router→worker 的上传那一跳（`PUT /v1/tasks/{id}/uploads/{file_id}`，
是全链路里唯一带 body、活得最久的一跳）只要连接抖一下，任务就被判死。这一跳在负载高时最容易抖，
所以红只在套件跑出现、且只出现在 `[router]`。等待上传就绪的那次轮询 GET 有同一个问题，而它的窗口
可以跨越整段解析时间。

对照之下，file-parse 网关侧早就把「传输层抖动」和「任务真失败」分得很清楚（`submission_unknown`、
`_remember_error` 只对 404／410 落终态、`_json_request` 对 GET 有界重试）。**弱的是 Router 自己这一跳**。

### 处理

- 上传那一跳做有界重试（3 次，0.2s 递增退避），**每次重新打开文件**：`file_chunks` 是一次性异步
  生成器，复用它会发出被截断的 body——这是最容易写错的修法，测试用产物内容把它钉住。
- 重试前先 GET 任务确认字节有没有落地：连接可能在 worker 收完字节、回响应之前才断，不确认就重发
  等于把同一份内容写两遍。已落地就直接进入就绪等待，不再发第二次。
- 就绪轮询的 GET 同样容忍传输层抖动，但**连续** 3 次失败仍收口——worker 真消失时不能把提交吊住。
- 判定条件带状态码：`(502, upstream_unavailable)`／`(504, upstream_timeout)` 才是传输层；503
  `upstream_unavailable` 是「没有健康 worker」，不该重试。
- 提交 POST 本身**不重试**：它不幂等，重发可能建出第二个任务。失败仍走原有的取消补偿。

### 教训

**「负载敏感」是描述不是诊断。** 这条被记成 flake 之后，两次套件跑都靠单跑复核放行；真正的机制一直
在代码里。把它留在 flake 名单里，等于给一个用户可见的失败发了通行证。

**否证要看功率。** 第一版探针 0 命中如果被当成结论，这条债会继续躺着——采样窗口必须配得上待证的
窗口宽度。

### 验收

- 新增 `tests/unittest/test_router_submit_transport.py`：**4 passed**，全部确定性、单跑 2.8 秒。
  抖动一次 → 任务完成且产物内容正确；每跳都失败 → 恰好 3 次尝试后落 `failed`（有界）；字节已落地而
  响应丢失 → 只发一次（`upload_attempts == 1`）；就绪轮询抖动一次 → 任务完成。
- api／tasks／router／file-parse 簇（39 个文件 + 新文件）`-n 8`：**1011 passed**，0 红。
- 改动前那轮同簇曾红过的 `test_task_api::test_router_lease_timeout_does_not_expire_other_worker_results`
  在改动后两轮里一次绿一次红、单跑绿，是这一簇既有的负载 flake，与本项无关。
- 完整套件 `-n 8` 身份门禁：**failing 0／no drift**。本轮负载 127，12 条红全部落在
  `test_server_tiers::test_cli_entrypoints`，单跑 **65 passed**，当时按负载 flake 定性并留下一句
  「该模块会真的起 uvicorn」。**那句定性是错的**，两处都错：该测试把 `uvicorn.Server.run` 换成了记录
  参数的 lambda，根本不监听端口；也不是负载——它是 D-29 自己引入的 CLI 接线缺陷，见 D-31。
- `ruff format`／`ruff check` 对 `mineru/kit/router/tasks.py`、`mineru/kit/router/proxy.py` 与新测试全绿。

## D-31：一条「负载 flake」原来是上一项自己埋的 CLI 接线缺陷（2026-11-13）

D-30 收尾时把 `test_server_tiers::test_cli_entrypoints` 记成「真实启动 + 等待上限」型负载敏感用例。
**那句话没读过那行代码**：该测试把 `uvicorn.Server.run` 换成一个记录 `server.config.app` 的 lambda，
既不监听端口也不等待。把完整套件带 traceback 重跑一次，红只出现 2 条，失败原因是一行 click 用法错误：

```
Error: No such option '--retention-seconds'.
```

### 机制

D-29 给 `mineru/kit/commands/api_server.py` 加了 `--retention-seconds`（带 `envvar=MINERU_API_RETENTION_SECONDS`）
并把非 None 的值**转发**给 `parser_api_server.main.main(args=...)`。但接收端 `mineru/parser/api_server.py`
的 click 命令**从来没定义过这个选项**，`create_app(retention_seconds=...)` 在 CLI 层没人调用。于是：

- `mineru kit api-server --retention-seconds 3600` → `No such option`，**服务起不来**；
- `mineru-api --retention-seconds 3600` 同样不认（模块入口也没有）。

触发向量是 `mineru/kit/router/workers.py:apply_to_env()`——它为了 uvicorn reload 的子进程把该变量写进
`os.environ`。同一 xdist worker 里先跑过 router 用例，后面的 kit 入口就会读到它并多转发一个参数。这**正好
解释了两个现象**：为什么只有 `kit` 与 `standalone` 变体红（`module` 变体直接调 click app，从不读这个
envvar），以及为什么红在轮次之间换身份、在 `-n 8` 下时隐时现——取决于哪个 worker 先跑过 router。

而 D-29 的测试全绿，是因为 `test_kit_cli_forwards_explicit_retention` 把接收端整个换成 `MagicMock`：
断言「参数被拼进了 args」为真，接线却从未被经过。**文档也早就承诺过**这个参数
（`docs/next/cli/mineru-kit-api-server.md` 的参数表与示例）——D-29 那条「文档已承诺 ≠ 代码已实现」的
教训在同一处重演了一遍。

### 处理

- `mineru/parser/api_server.py`：CLI 补 `--retention-seconds`（`IntRange(min=0)`，未设时由
  `resolve_retention_seconds` 读环境变量，校验只留一处），并把值传进 `create_app`。
- 端到端接线门 `test_retention_flag_reaches_both_cli_entries`：只替 `uvicorn.Config`（为了不真的监听），
  两个入口都走真实解析与真实 `create_app`，断言 `state.file_store.retention_seconds` 拿到值、输出里没有
  `No such option`。显式参数、默认值、经 kit 的环境变量三条路径各自钉住。
- 结构性 parity 门 `test_api_server_forwards_only_options_the_target_accepts`：扫 kit 命令源码里出现的
  每个 `--flag` 字面量，要求在接收端 click 命令的 params 里存在。转发测试可以永远把接收端 mock 掉，
  这道门不行。当前 kit 转发 19 个参数，接收端声明 23 个，集合差为空。
- `test_cli_entrypoints` 显式 `delenv`：测试结论不该取决于同一 worker 里先跑过什么。

### 顺带结账的三项债

- `gradio_app.css` 的 4 条无生产者选择器已删除，`SUSPECTED_DEAD` 缩短为空集。核对方式是**全仓取证**而不是
  「看一眼界面」：类名只出现在样式表、守卫测试与 ADR-0044 里，Python（含 `elem_classes=`）、JS、HTML、
  desktop 侧零命中——没有任何路径能把类名放进 DOM，规则永远匹配不到元素。浏览器只能证明某一次渲染里
  没出现，取证证明任何路径都发不出它。
- `pyproject.toml` 的 coverage `omit` 从 5 条缩到 1 条：其余 4 条指向的文件已随重构删除，CI 里没有
  coverage 阈值，清理不动门禁。
- `mineru/kit/gradio/conversion_service.py` 的 `F401`（未用的 `Literal`）删除。

### 更正（同日）：影响面比记录的大，而且这是相对上游的回归

写这一节时我只查了 fork，没查上游。补查后两件事要更正：

1. **上游有这个选项。** `upstream/master:mineru/parser/api_server.py` 里 `--retention-seconds` 带
   `envvar="MINERU_API_RETENTION_SECONDS"` 与 `IntRange(min=0)`，`upstream/master:mineru/kit/router/workers.py`
   的托管 worker 命令行也带着它。fork 在界面装配重构（`adebd8e0` 一带）之后**丢了接收端的定义**，转发端和
   命令行都还在。所以这不是 fork 的设计，是一条 fork 相对上游的**回归**；本轮把选项按上游原文补回（含
   `envvar` 与 help 文案），不再自写一份。
2. **受损面不止手工命令行。** `ManagedLocalWorker.command()`（`mineru/kit/router/workers.py:230`）由
   `56f90f98`（2026-10-10，上游）起就在 worker 命令行里显式带 `--retention-seconds`。取 D-31 之前的
   `api_server.py` 跑同一条命令行实测：`Error: No such option`，进程起不来。也就是说
   **`mineru-kit router` 托管的每一个本地 api-server worker 都无法启动**——Router 的本地 GPU 路径整条是断的，
   比「手工敲 `mineru kit api-server --retention-seconds` 才报错」严重一个量级。修复后同一条命令行
   `retention: 86400` 落到 `state.file_store.retention_seconds`。

为什么没被测试抓到：parity 门当时只扫 `mineru/kit/commands/api_server.py`，没扫 `router/workers.py` 这条
**第三条**转发路径。现已把两个文件一起扫（`test_api_server_forwards_only_options_the_target_accepts`）。



**结论里的每个技术断言都要能指到行。** 上一段那句「该模块会真的起 uvicorn」是从 conftest 里另一条
注释外推来的，没读这一行 `monkeypatch.setattr("uvicorn.Server.run", ...)`，于是一个真实缺陷被写成了
环境噪声，多活了一轮。

### 教训

**参数化维度上的分布是线索，不是噪声。** 红只落在 `kit`/`standalone` 而 `module` 全绿——这种「恰好是
这一组」的形状只能由代码结构解释。按负载定性之前，先问为什么偏偏是这一组。

**转发测试把接收端 mock 掉，等于没测接线。** 跨命令边界的参数需要静态 parity 门，不能只靠「参数被
拼进去了」的断言。而且门的覆盖面要按**边**算，不按模块算：kit→api-server 与 router→api-server 是两条边，
只钉一条等于放走另一条。

**结论里的每个技术断言都要能指到行。** 上一段那句「该模块会真的起 uvicorn」是从 conftest 里另一条
注释外推来的，没读这一行 `monkeypatch.setattr("uvicorn.Server.run", ...)`，于是一个真实缺陷被写成了
环境噪声，多活了一轮。

**归因要连上游一起查。** 同一节里我把「接收端没有这个选项」写成 fork 的设计选择，因为只 grep 了 fork。
`git show upstream/master:<同一文件>` 一条命令就能看出这是 fork 在重构中丢掉的上游能力——定性不同，修法
也不同：对齐上游原文，而不是自写一份 help 与校验。

### 验收

- `test_resource_retention.py` + `test_server_tiers.py`：**88 passed**；kit／gradio／webui／api-server
  日志簇（7 个文件）：**452 passed**；`test_licensing_compliance.py`：**7 passed**。
- 完整套件 `-n 8` 身份门禁：**failing 0／no drift**（结果见下节，跑完后回填）。
- `ruff format`／`ruff check` 对改动的产品文件与四个测试文件全绿；`pyproject.toml` 仍可被 `tomllib` 解析。


## D-32：Router 配置不该留在父进程环境里（2026-11-13）

D-31 把「kit 入口多转发一个参数」的触发向量指到 `RouterSettings.apply_to_env()`，但当时没查清**谁在调它**。
这轮补查：`grep -rn apply_to_env mineru tests` 显示**没有任何测试直接调用**它，唯一的写入者是
`tests/unittest/test_kit_commands.py:944` 的 `runner.invoke(app, ["router", "--reload", "--local-gpus", "none"])`
——它在**测试进程内**跑 router 命令，而 `apply_to_env()` 在 `uvicorn.run` 之前执行。探针实测：这一条命令之后
`os.environ` 里永久留下 7 个变量，包括 `MINERU_API_RETENTION_SECONDS=86400`。

### 三条通道各自的真相

- **非 reload 路径**：`uvicorn.run(create_app(settings), ...)` 直接拿配置对象，写环境是**纯副作用**，没有读者。
- **reload 路径**：uvicorn 的内建 reloader 另起子进程且不接受 `env=`，环境变量是它唯一的配置通道——这里
  必须写，但没有理由写得比那次 `run` 更长。
- **保留期**：`RouterSettings.from_env()` 不读 `MINERU_API_RETENTION_SECONDS`，托管 worker 的命令行又显式带
  `--retention-seconds`。这个键写进环境**从来没有消费者**，只是恰好被 D-31 那条 kit 转发链读到了。

### 处理

- `mineru/kit/router/workers.py`：`apply_to_env()` 拆成 `as_env_mapping()`（只含 reload 子进程会读回的键，
  保留期不在其中）与 `env_scope()` 上下文管理器（进入时写入，退出时逐项还原到先前的值／缺失状态）。
- `mineru/kit/router/cli.py`：非 reload 分支不再碰环境；reload 分支 `with settings.env_scope(): uvicorn.run(...)`。
- `mineru/parser/api_server.py`：`--retention-seconds` 按上游原文补 `envvar="MINERU_API_RETENTION_SECONDS"`
  与 help 文案（见 D-31 更正一节）。
- 新门 `test_router_reload_restores_process_environment`：断言运行期**确实**写进了通道（否则门会空转）、
  保留期**不在**通道里、命令返回后八个键一个不剩。`test_server_tiers.py` 的显式 `delenv` 保留为纵深防御，
  注释改为说明通道已被还原。
- parity 门扩到 router→api-server 这条边（见 D-31 更正一节）。

### 顺带：`test_managed_process_control` 那条红本轮**没有复现**

套件里 `assert False is True`（`test_managed_process_control_works_across_subprocess:98`），即
`control.request_shutdown(timeout_sec=3.0)` 返回 False。读实现：`request_shutdown` 先置位再
`_connection_ready.wait(timeout)`，所以这 3 秒覆盖的是**子进程冷解释器 + `mineru` 包导入**，不是它名义上的
「等待关闭确认」。生产调用方不共享这个语义：router 停止用 `10.0 * 0.4 = 4s`、gradio 用 3s、doclib 用
graceful cap，它们面对的都是**已经连上**的子进程。因此只改测试预算（父侧 30s、子侧 35s），并把
`returncode`／`stdout`／`stderr` 放进断言消息，让下一次红自带现场。

取证边界要说清：单跑该测试 **0.07s**；16 个 busy loop（load avg ≈ 23）下连跑 12 次**全绿**；它只在完整套件里红。
所以「CPU 压力」不足以复现，红需要 8 个 xdist worker 同时抢解释器与文件系统——这是**推断**，不是本轮证明的结论。

### 同一类的第二处：`test_runtime_ownership` 的调度预算

本轮身份跑里另一条被脚本标成「负载 flake」的是
`test_owner_close_waits_for_document_and_allows_its_lazy_models`。它**不是**慢测试——单跑 **0.07 秒**，
16 个 busy loop 下连跑 12 次全绿。红来自测试内部的 `entered.wait(3)` / `work.result(timeout=3)`：这些等待
覆盖的是**线程被调度到**，不是任何模型 I/O（模型构造已被替身替换）。本轮身份跑结束时一分钟负载 460，
3 秒的调度等待就成了抛硬币。

改法与上一处同形：安全阀抬到 30 秒，**唯一的语义断言 `closing.result(timeout=0.05)` 保持不动**——它要求
「关闭仍被在飞的文档挡住」，而文档只在 `continue_document` 置位后才结束，所以这条断言与负载无关；把它
一起放大就等于取消断言。

同一文件里还有 10 多处 1–3 秒的同类安全阀（`release.wait(3)`、`entered.wait(3)` 等）。本轮**只抬被观察到红的那
一处**：其余没有红过，批量放大是在猜。它们仍是同一形状的残留风险，记在这里而不是动代码。

### 验收

- 探针：`mineru-kit router --reload` 之后 `left behind: {}`；同一条托管 worker 命令行 `retention: 86400` 落到
  `state.file_store.retention_seconds`。取 D-31 之前的 `api_server.py` 跑同一条命令行则 `No such option`。
- kit／managed-process／retention／tiers／router-admin／router-cascade／v1-router／kit-launch 八文件簇：
  **382 passed**；runtime-ownership／managed-process／retention／tiers／licensing 五文件簇：**123 passed**。
- 完整套件 `-n 8` 身份门禁：**no new red**（`failing 2`，两条单跑均通过，按负载 flake 记录；本轮结束时
  一分钟负载 460）。**不宣称套件无 flake**：`test_gradio_lifecycle::test_real_launch_queue_and_first_interrupt`
  仍是唯一没查清为什么对负载敏感的已知条目（它真的起 Gradio 服务与 `gradio_client`，预算 50 秒）。
- `ruff format`／`ruff check` 对六个改动文件全绿。




