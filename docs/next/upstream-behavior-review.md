# fork 与上游 4.1.7 的行为差异审查

对照 `sync/upstream-4.1.7`（= 上游 `21d6eea0`）逐文件比对，只回答一个问题：
**fork 相对上游，是加东西，还是改了上游已有的行为。**

比对方法：`git diff --numstat sync/upstream-4.1.7 HEAD -- mineru`，再按「上游是否存在该文件」
分类，并对两边都有的文件比对顶层符号集合与路由路径字面量。工具输出全部落盘
（`/tmp/ns.txt`），结论按符号与路径给出，不靠印象。

## 总量

| 类别 | 文件数 | 说明 |
|---|---|---|
| fork 全新模块 | 11 | 纯增量 |
| 上游文件、fork 有改动 | 16 | 其中 15 个**未删除任何上游符号** |
| 有实质重写的上游文件 | 1 | `mineru/parser/api_server.py` |

fork 全新模块：`parser/{api_errors,jobs_bridge,jobs_contracts,jobs_outputs,jobs_projection,jobs_service,jobs_translate,monitor_routes,payload_bytes}.py`、
`tasks/journal.py`、`utils/service_url.py`。

15 个上游文件里 fork **只加不删**，加的东西一共 6 个符号：
`integrations/docvortex.actual_parse_tier`、`parser/task_backend.translate_options_for_execution`、
`tasks/contracts.{OutputFileRef,OutputFiles,TaskPagesProgress}`。其余改动是小段增补
（`queue/store.py` 的 `delete`、`doclib/services/search_svc.py` 的 `file_name`/`filename` 双读、
`types.py` 再导出、`version.py` 版本标签等）。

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

## 明确的行为差异（不是纯增量）

第 1、3、4 行是有意的**行为**差异；第 2 行只是**默认值**差异——显式配置了就按配置的来，
配完之后与上游行为一致。

| # | 差异 | 上游 | fork | 依据 |
|---|---|---|---|---|
| 1 | 启动期 tier 校准 | 按硬件/后端算出可用 tiers | 接受同名参数但**不做启动期校准** | 内容驱动的降级会带来不可复现的 tier 选择；tier 策略保持显式 |
| 2 | 默认可见 GPU | 不写 `CUDA_VISIBLE_DEVICES`，由引擎自行决定 | **未显式配置时**写入 `"0"`，即默认第一张卡；已设置的值（含空串）原样沿用，`--gpu` / `--local-gpus` 通过子进程环境表达 | ADR-0037。选别的卡或多张卡是配置项：`CUDA_VISIBLE_DEVICES=1`、`--gpu 2`、`--local-gpus 0,1`，行为与上游相同 |
| 3 | 请求校验严格度 | 容忍未知字段 | `_PYDANTIC_CONFIG` strict / `extra="forbid"`，未知字段 422 | 契约漂移要当场失败，不要静默吞掉 |
| 4 | 过期产物的读取 | 到期即由清理路径处理 | 读取口 `FileStore.get_file` **把过期 parse_output 当不存在** | 结果保留期语义；输入文件不适用（其过期是上传窗口语义） |

第 2 行容易被读成「fork 只能使用第一张卡」，那不是本意：`prefer_first_cuda_device()` 只在
`CUDA_VISIBLE_DEVICES` **未设置**时写入默认值，其余一律原样返回。需要跨卡时给
`CUDA_VISIBLE_DEVICES=0,1`（或 `--gpu 0,1`、`--local-gpus 0,1`）即可，与上游行为一致。

## fork-only 的额外保证（纯增量）

跨重启恢复（中断的 running 记为 failed，不续跑 pending）、提交点 429 准入、`queued_ahead`、
Tasks 面按实际输出构造声明 `task_output_formats`、`parse.tier` 报告实际执行档位、
按 surface 选择错误体形状、下载 MIME 与 `Content-Disposition` 对齐并支持单段 Range/206/416、
monitor 只读快照与 TTL 复用、vLLM flashinfer JIT 环境修正、版本标签 `+narrative`。

## 已知未对齐项

上游 Tasks 面测试当前 7 条失败：5 条是 jobs / `/v1/files` 的存在性（上表的替换所致，按 D1-a 保留），
2 条待读断言（`test_hash_preflight_sends_only_missing_file_bytes[router]`、
`test_tasks_only_routes_and_health[api]`）。逐条定性见 `tests/unittest/conftest.py` 表旁注释，
数量由 `scripts/ci/check_tasks_parity.py` 按测试身份统计。

## 一处需要修正的历史表述

`test_task_api.py:234` / `:1151` 这类断言的来源是**上游测试文件**，它们要求
`GET /v1/parse/jobs/{job_id}`、`GET /v1/files` 返回 404。此前几轮我把它叙述成「上游删了 jobs 面」，
这不精确：上游删的是**轮询路由**，jobs 的创建与内部存储仍在。fork 的差异因此更准确的描述是
「实现被换成投影 + 轮询路由被保留」，而不是「fork 多保留了一整个上游没有的面」。
