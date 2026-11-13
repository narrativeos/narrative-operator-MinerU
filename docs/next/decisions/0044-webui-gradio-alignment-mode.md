# ADR-0044: WebUI／Gradio 的上游对齐模式

- 状态: Accepted（决定：分面对齐——结构已达成、行为跟随上游、fork 增量记为分歧）
- 日期: 2026-11-12
- 关联: [ADR-0039 D3](./0039-upstream-sync-deferrals.md)、[ADR-0038](./0038-macos-vlm-engine-mlx.md)、[ADR-0041](./0041-tasks-jobs-coexistence.md)、[backlog D-15](../backlog.md)、[backlog D-28](../backlog.md)

这份说明收口 backlog D-15。写它的原因是 D-15 的**目标本身已经不存在**，而它下面挂的两个疑点（结构要不要
迁、JS observer 要不要改）在核过代码后各有了确定答案。

## 事实

### D-15 的原目标是过时归因

`ADR-0039` D3 写的是「上游把 WebUI 入口迁到 `mineru/cli/gradio_app.py`，本轮不接入」。这条描述停在
上游的一个中间形态：

| 上游提交 | 日期 | 事实 |
| --- | --- | --- |
| `34e5d2ff` | 2025-06-26 | 加入 `mineru/cli/gradio_app.py` |
| `d7437694` | 2026-06-17 | `feat: add mineru-kit`——该文件被删除 |
| `da5c6e01` | 2026-09-04 | `feat: refactor mineru-kit structure and introduce gradio command`——界面落进 `mineru/kit/gradio/` |

**上游当前树里没有 `mineru/cli/gradio_app.py`**，入口是 `mineru/kit/commands/webui.py` +
`mineru/kit/gradio/app.py:launch_gradio`——和 fork 同一形状。所以「采用上游 `gradio_app` 结构」既无
迁移对象，也无从验收。

### 两侧当前差异（HEAD vs `upstream/master`）

- 上游领先 fork 的 `mineru/kit/gradio` + `commands/webui.py` 提交数：**0**。
- 同名 Python 文件里逐字节一致的占绝大多数，差异只有 6 处：

| 文件 | 差异 | 性质 |
| --- | --- | --- |
| `commands/webui.py` | 71+/31− | fork 拆出可调用的 `launch_webui()`，`webui_cmd` 只做 CLI 解析（D-28） |
| `gradio/app.py` | 24+/0− | 许可署名 HTML `_render_attribution()`、`{{HEADER_API_DOCS_URL}}` |
| `gradio/i18n.py` | 5+/0− | 署名相关词条 |
| `gradio/client.py`、`gradio/conversion_service.py` | 各 3/3、2/2 | 内联 `Literal["auto","txt","ocr"]` → 共享 `mineru.types.OcrMode` |
| 其余 `gradio/**`（含 `_vendor/ofd2html`） | 0 | 一致 |

- fork 独有文件：`mineru/kit/launch.py`（763 行，`setup.sh`/`setup.ps1` 的启动器）、
  `mineru/kit/commands/queue.py`、`mineru/kit/monitor.py`、`mineru/resources/gradio_app.css`（313 行）。
- `mineru/resources/gradio_header.html` +10 行（API 文档链接与署名占位）。
- `mineru/kit/gradio/app.py:launch_gradio` 的签名与上游**逐项一致**（13 个关键字，含
  `tier: ServerStartupTier = "auto"`、`max_pages`）。
- 测试面：`test_kit_gradio*` 两侧各 32 个，**文件名集合完全相同**。
- `docs/next/cli/mineru-kit-webui.md` 与上游一致。
- `tests/unittest/conftest.py` 里已无 gradio／webui 跳过条目（只剩说明注释）；D-15 在测试层的延后标记
  其实在 `test_kit_gradio_i18n.py` 里——一条引用 ADR-0039 D3 的 `@pytest.mark.skip`，本轮删掉。
  `test_kit_webui_forwarding.py` 用 AST 钉住 `launch_webui` 转发关键字 ⊆ `launch_gradio` 形参。
- `pyproject.toml` 的 `[tool.coverage.run] omit` 仍列着 `*/gradio_app.py`——两侧都不存在的文件，
  是这条已失效归因在配置里的残留。

### JS 层的两处真实差异

`mineru/resources/gradio_app.js` 与上游差 26 行，集中在两点：

1. **`refreshMineruCustomHtml()` 不再调用 `statusTimer.sync()`**（上游在该函数首行调用）。fork 的
   计时认领链改由两处承担：`gradio_conversion.js:35` 在 `begin` 时调 `showPreparing()`；
   `gradio_status_timer.js:26` 的 `render()` 发现 `activeSpan.isConnected === false` 时自调 `sync()`
   （10 ms tick）。fork 树内 `sync()` 已无 observer 调用点。
2. **点击分派里 `.mineru-convert-button` → `showPreparing()` 分支被 `.mineru-queue-action` 分支替换**
   （fork 队列 UI 的操作按钮桥接，把 `action:task_id` 写进隐藏输入框 `mineru-queue-action-input`）。
   上游的 `showPreparing()` 触发点因此比 fork 多一条：Gradio 事件绑定失效时点击仍会点亮准备态。

「observer 自观察是否在浏览器里循环」这个疑点，静态可判：**两侧的守卫相同**——`uiObserver` 都有
`refreshPending` 同帧合并、`requestAnimationFrame` 内 `disconnect()` → 刷新 → 重新 `observe()` 的
自写入隔离，以及 `[data-mineru-local-timer], [data-mineru-local-animation], [data-mineru-page-live]`
的本地节点过滤（`gradio_app.js:70-91`）。fork 额外把 `sync()` 从刷新路径摘掉，等于少一处会写
`data-mineru-local-timer` 的来源。**没有证据表明存在循环**，这一项不需要改代码。

## 决策

按面对齐模式，而不是整目录采用上游：

1. **结构面：已对齐，不引入兼容别名。** 不新建 `mineru/cli/gradio_app.py`，不为它加转发 shim。
   D-15 从「待设计」改为「已达成」，并更正 ADR-0039 D3 与收口清单第 3 条的归因。
2. **行为面：跟随上游。** `launch_gradio` 签名、`SERVER_STARTUP_TIERS` 的 `auto` 校验、托管参数集合、
   `--max-pages` 语义都保持上游形状；`test_kit_webui_forwarding.py` 的 AST 门禁继续作为防回归。
   help 文案差异（`Maximum pages per PDF conversion` vs `per non-Flash PDF conversion`）属文案不改行为，
   保留 fork 更精确的那份。
3. **fork 增量面：记录分歧，不回流伪装成上游行为。** 许可署名（`_render_attribution` +
   `gradio_header.html` + `gradio_app.css`）、queue UI 桥接、`launch_webui()` 可调用入口、`OcrMode`
   类型收敛，都是 fork 自有面，按 AGENTS.md 的上游权益规范记进 `docs/next/upstream-behavior-review.md`。
4. **JS observer：判定为已消解。** 不改 `gradio_app.js` 的守卫；改为补一条断言，把「刷新路径内不得
   出现 `statusTimer.sync()`」与「`sync()` 只在 `render()` 的失联分支被调用」钉住，防止未来把上游那行
   顺手合回来又没人复核。

## 备选方案

- **照 backlog 原文迁到 `mineru.cli.gradio_app`**：无对象，且会造出一个上游已删除的形状。
- **整目录采用上游 `mineru/kit/gradio` + `gradio_app.js`**：丢许可署名（违反许可附加条款第 2 条，
  `test_licensing_compliance.py` 会红）、丢队列 UI 桥接、并把 `OcrMode` 退回内联 `Literal`。
- **保持现状且不改文档**：D-15 会一直挂在待办上，且 ADR-0039 D3 继续传播一个已失效的上游形态。

## 影响

- 公开面不变：`mineru.kit.commands.webui.__all__` 仍是 `["launch_webui", "webui_cmd", "main"]`；
  `launch_webui` 是 fork 供 `debug_gradio.py` 等非 CLI 调用方使用的入口，上游没有该函数。
- 本轮只动文档与一条 JS 断言，**产品代码零改动**；解禁一条测试 skip，不改任何契约。
- ADR-0038 的 `mlx-vlm` 平台标记与 gradio 依赖范围（`>=6.21,<7`）不受影响。

## 门

本轮已落地：

1. `docs/next/decisions/0039-upstream-sync-deferrals.md`：D3 加状态行与归因更正，收口清单第 3 条标注关闭。
2. `docs/next/backlog.md`：D-15 行改为「已达成（ADR-0044）」，D-13 行尾的「仍是独立待设计项」一并更正。
3. `docs/next/upstream-behavior-review.md`：补 fork 的 WebUI 增量清单（署名、queue 桥接、`launch_webui`）。
4. `tests/unittest/test_kit_gradio_status_timer.cjs`：钉住第 4 条决策的三条形状——observer 驱动的刷新路径
   内 `sync()` 调用数为 0；`gradio_app.js` 里不出现对计时认领的调用；`gradio_status_timer.js` 里 `sync()`
   的调用点只有 `render()` 的失联分支，且认领入口（`gradio_conversion.js` 的 `begin` → `showPreparing()`）
   仍在。同时删掉 `test_kit_gradio_i18n.py:test_browser_local_status_timer_lifecycle` 上那条引用
   ADR-0039 D3 的 `@pytest.mark.skip`——它就是 D-15 在测试层的延后标记，复核结论是「不循环」，解禁后
   `test_kit_gradio_i18n.py` **7 passed／0 skipped**。

未做（另轮）：`pyproject.toml` 的 coverage `omit` 里那条 `*/gradio_app.py` 属配置清理，与本决策无关，
不要顺手混进对齐轮。

## 待确认

1. 队列 UI 桥接是否长期保留在 WebUI 里。D-13 已把执行面收进 Tasks 内核，WebUI 的 `.mineru-queue-action`
   仍走 fork 独有的 `mineru/queue`（ADR-0041 D1-d 复用 `QueueStore`）；要不要在同一轮里把它改指 Tasks
   面，是一个产品选择。
2. `gradio_app.css` 的 313 行 fork 样式是否值得回流上游。回流需要说明与 MinerU 的关系，且不带动
   署名逻辑一起上去。
