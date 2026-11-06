# ADR-0040: fork 产物用 local version label 标记

- 状态: 已接受
- 日期: 2026-11-06
- 关联: [ADR-0039](./0039-upstream-sync-deferrals.md)

## 背景

fork 与上游用同一个版本号（`4.1.7`）时，产物无法区分：wheel 文件名、`/v1/health` 的
`version`、`/monitor/state`、Router 状态、doclib 服务信息、匿名 telemetry 的
`app_version`、以及 MiddleJson 的 `producer.version` 全都只报 `4.1.7`。排障时看不出
问题是出在 fork 的改动还是上游实现，DocVortex 那条 git pin（ADR-0039 D6）也失去了
对应的 MinerU 侧标识。

## 决策

`mineru/version.py` 使用 PEP 440 的 local version label：

```python
__version__ = "4.1.7+narrative"  # 基线是上游 4.1.7
```

- 基线号继续跟随上游：同步上游时先取上游发布号，再补 `+narrative`。
- 只改这一处。版本号是 `dynamic = ["version"]` 的 `attr` 来源，包元数据与各状态接口
  都从这里取值。
- 语义是"我们对上游 4.1.7 的构建"，不是新的上游版本。

### 影响面

上报 `__version__` 的位置：`/v1/health`、`/monitor/state`、Router 状态、doclib 服务信息、
telemetry `app_version`、`FileParseInfo.parser_version`、MiddleJson `producer.version`、
`mineru --version`。

`parser_version` 与 telemetry 字段都只是记录字段，**不参与任何缓存键**，因此抬版本号不会
让 doclib 的解析缓存整体失效。`packaging.Version` 认为 `4.1.7+narrative > 4.1.7`，所以
`mineru>=4.1.7` 这类约束仍然匹配。

### 发布链路

- `scripts/ci/check_release.py` 用 `packaging.version.Version` 解析 `__version__`，接受
  local label；release tag 形如 `mineru-4.1.7+narrative-released`，与源码提交校验逻辑一致。
  注意它的正则把行尾锚在字符串结束处，`__version__ = "…"` 行**不能带行尾注释**，注释写在上一行。
- 公共 PyPI 上 `mineru` 这个名字归属上游，fork 产物只发到自己的索引。若将来要发公共索引，
  必须改用 fork 专属包名，local label 不能替代命名空间区分。

### 备选方案

- `4.1.7.post1`：能被所有工具接受，但表达不了 fork 身份，且下一次同步上游时容易和上游的
  post 发版撞号。
- `4.1.7.narrative`：不是合法的 PEP 440 版本号。
- 独立包名（如 `mineru-narrative`）：区分最彻底，但要改导入名与所有安装文档，不属于本轮。

## 后果

- 任何一处版本号出现 `+narrative` 就代表 fork 产物，跨系统排查时能立刻定责。
- 与上游同步是一次两步动作：抬基线号 + 保留后缀，写在 ADR-0039 的同步流程旁边。
