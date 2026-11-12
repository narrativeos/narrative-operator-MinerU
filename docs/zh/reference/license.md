# 许可与合规

MinerU 依据 [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) 进行许可，并受仓库根目录 [`LICENSE.md`](https://github.com/opendatalab/MinerU/blob/master/LICENSE.md) 中附加条款的约束。除附加条款明确修改或补充之处外，其他权利与义务均适用 Apache License 2.0。

## 1. 商业使用与门槛

MinerU 可以在不取得单独商业许可的情况下用于商业用途。只有当你及你的关联方按合并口径计算满足以下任一条件时，才需要在继续使用前从 MinerU Team 取得单独的商业许可：

| 条件 | 阈值 |
| --- | --- |
| 月活跃用户数（MAU） | 超过 1 亿 |
| 月总收入 | 超过 2000 万美元 |

“关联方”指直接或间接控制你、受你控制，或与你处于共同控制之下的任何法律实体；“控制”指通过股权、表决权、合同安排或其他方式直接或间接决定某一实体管理和经营事项的能力。

## 2. 在线服务标识义务

如果你基于 MinerU 向第三方提供在线服务，必须在下列位置之一清晰明确地标明其使用了 MinerU：

- 相关产品或服务的操作界面；
- 对外公开文档的显著位置。

MinerU 自身提供的入口已经内置该标识，可直接作为合规参考：

| 入口 | 标识位置 |
| --- | --- |
| WebUI（`mineru-webui`） | 界面底部页脚：「文档解析能力由 MinerU 提供 · 许可协议」 |
| V1 HTTP API（`mineru-api`） | `/docs` 与 `/openapi.json` 首页说明及 `info.license` 字段 |
| Router / File Parse / Doclib 服务 | 各自 OpenAPI 文档首页说明与 `info.license` 字段 |
| 监控页（`/monitor`） | 页面页脚的 MinerU 标识与许可链接 |

标识文案与链接的唯一来源是 `mineru/licensing.py`。二次开发或换肤时，请保留等效的界面或文档标识；移除标识会导致许可自动终止。

## 3. 许可终止

出现以下任一情形时，本许可及许可项下授予的全部权利自动终止，许可方无须另行通知：

- 依据第 1 条应当取得单独商业许可，但未在继续使用前取得；
- 未履行第 2 条的标识义务。

## 4. 再分发时的注意事项

按 Apache License 2.0 第 4 条分发或再分发 MinerU（含修改版本）时，需要同时：

1. 随附 `LICENSE.md` 与 `NOTICE`（Python 发行包已内置这两个文件）；
2. 保留源文件中原有的版权与许可声明；
3. 在修改过的文件中注明变更；
4. 保留第三方声明。第三方组件及其许可见 `NOTICE` 与随各组件分发的许可文件（例如 `mineru/resources/pdf_preview/vendor/pdfjs/` 下的 `LICENSE*`）。

## 5. Fork 与上游权益

本仓库是 [opendatalab/MinerU](https://github.com/opendatalab/MinerU) 的源码 fork。MinerU 的名称、标识、模型、论文与上游源码归 OpenDataLab 所有：

- 上游代码继续适用本协议，fork 的增量与上游一同在同一协议下分发，**不主张对上游代码的独立权利，不做任何重新授权，也不改动 MinerU Team 公布的附加条款**；
- 许可条款、Middle JSON 协议与公共 API 定义的解释权归上游；本 fork 与 OpenDataLab 无隶属关系，未获其背书或支持；
- 产物版本号带 `+narrative` local label（ADR-0040），使 fork 构建不会被误认为上游发布；
- fork 自有模块（`mineru/queue`、`mineru/translate`、`mineru/monitor`、`mineru/licensing.py`、`mineru/parser/jobs_*`、`desktop/` 等）由本仓库维护者负责，其缺陷不应提到上游；
- 与上游的有意差异逐条记录在仓库内 `docs/next/upstream-behavior-review.md`，其中多数是产品立场而非缺陷；
- 再分发时除本协议要求的 `LICENSE.md` 与 `NOTICE` 外，请保留对上游的署名，不要把 fork 的改动描述成上游的行为。

## 6. 常见问题

**本地 CLI、SDK 或离线批处理需要标识吗？** 第 2 条针对的是向第三方提供在线服务的情形；自用与离线处理不触发标识义务，但再分发仍需遵守第 4 节。

**内部部署给本公司员工使用需要标识吗？** 属于面向内部用户的部署，不属于向第三方提供在线服务；如对外部用户开放，则需要标识。

**标识必须写成固定措辞吗？** 附加条款只要求「清晰明确」，未规定措辞。使用与 MinerU 无关联的自有品牌时，仍需以用户可见的方式说明使用了 MinerU 并链接到许可协议。

协议原文以 [`LICENSE.md`](https://github.com/opendatalab/MinerU/blob/master/LICENSE.md) 为准；本页是操作说明，不构成对协议条款的修改。
