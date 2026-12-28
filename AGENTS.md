# MinerU 项目指南

MinerU 将复杂 PDF、扫描件、图片及各类办公与网页文档转化为高保真、AI-ready 的 Markdown 与结构化数据（Middle JSON），
旨在成为开发者与 AI Agent 处理本地文档的默认基础设施。

核心产品理念：**本地优先与隐私可控**、**质量分层与诚实契约**
（`flash` / `basic` / `standard` / `advanced` 与底层模型后端解耦）、**一次解析多格式复用与精准溯源**。

## 架构与单一真相源

- **双仓分工（单向依赖 `MinerU -> DocVortex` 公开接口）**：
  - `docvortex`（Python + Rust）独立拥有原生文档解析、PDF 基础访问/长页分页准备、共享 Model JSON 2.0 与 Middle JSON 2.1、
    确定性后处理、素材、七种通用渲染
    （Markdown/HTML/LaTeX/DOCX/EPUB/PDF/Structured Content）与导出，不得反向依赖 MinerU。
  - `MinerU` 专注 AI 推理（Layout/OCR/MFR/Table/VLM/Hybrid）、
    多硬件运行时调度、可选 LLM 增强、Content List V1/V2 及产品层。
    不得导入 DocVortex 私有实现，也不保留已迁移能力的第二份实现。
- **代码分层**：
  - 推理与分析：`mineru/model/`（模型与 `runtime/` 设备/会话/资产管理）
    → `mineru/backend/`（`analyze.py` 统一分析门面、PDF OCR/VLM/Hybrid 与可选 LLM 增强）
  - 协议与渲染：`mineru/types.py`、`mineru/integrations/docvortex.py`（`MinerUMetadata` 校验）、
    `mineru/render/`（九种输出门面，自有 Content List V1/V2）
  - 三层产品面：无状态 Tool SDK 与工具（`mineru/parser/`、`mineru/kit/`、`webui/`）、
    异步 V1 服务（`mineru/tasks/`、`mineru/kit/router/`、`mineru/kit/file_parse/`）、
    有状态本地文档库与 Agent 入口（`mineru/doclib/`、`mineru/cli/`、`skills/mineru/`）
- **真相源索引**（不在本文件重复抄写易漂移的版本号、参数表与历史细则）：
  - 依赖与 Ruff/Pytest 配置：`pyproject.toml`
  - 架构与不变量：`docs/next/architecture.md`、`docs/next/code-map.md`、
    `docs/next/invariants.md`、`docs/next/pitfalls.md`
  - 档位、配置、设备与协议：`docs/next/tiers.md`、`docs/next/config.md`、
    `docs/next/onnx-device.md`、`docs/next/middle-json/`、`docs/next/decisions/`
  - 人工/交互式深度需求审阅与故障验收指南（按需查阅）：`docs/next/review-guide.md`

## 核心工程原则：收益匹配与全局防“打地鼠”

本节适用于**全项目所有模块的代码编写与评审**：

- **改动规模与真实风险匹配**：工程复杂度必须匹配问题在真实文档与生产环境中的发生概率和影响面。
  禁止为了极难触发的微小概率边角，堆叠大量特判分支、复杂状态机或重写重量级模块
  （如内置 TeX 渲染器、通用文档解析/渲染主干）。
- **启发式边界优先保守退化**：处理开放格式与非确定性输入
  （PDF、TeX、HTML、Markdown、OCR、表格文本、文件路径等）时，
  若安全改写需要完整语法或全局上下文知识，优先采用**原地保守退化或保持原样**，
  不手写半吊子词法/语法解析器。
- **共享层保持最大公约数**：进入 `MiddleJson` 的规范化文本与公式服务于多套下游消费者
  （Markdown/KaTeX、HTML/MathJax、LaTeX、DOCX/EPUB `latex2mathml`、PDF `ziamath`、AI Agent）。
  清洗时优先转为通用的标准 LaTeX 或等价 Unicode，
  避免主动引入单一渲染引擎专有方言（如仅 MathJax 识别的扩展宏）；
  无通用替代时优先保守保留原样，不为极罕见命令在渲染层叠加重型转译。
- **发现“打地鼠”及时做减法**：如果某条启发式路径在修补中不断膨胀、反复暴露同类边角反例，
  优先收敛范围或做减法退化，停止继续叠补丁。

## 核心不变量（最高优先级红线）

1. **隐私与凭证边界**：无显式远端授权（请求参数、规则或显式远端配置）绝不静默上传文档；
   API Key 与 `doclib.auth.token` 不落日志、不进诊断输出、不做匿名降级。
2. **档位诚实与路由语义**：显式请求的 PDF/图片档位不可用时必须报错，不静默降档；
   `extensions["mineru"]` 仅记录实际执行的 `tier` 与 `parse_mode`（`extra="forbid"`），
   生产者版本位于 `metadata.producer.version`。
   原生解析路径允许已设计的局部质量增强（如低置信度布局回落、单字异常修复），
   但不得破坏显式策略边界或无控制地退化为整页 OCR。
3. **协议、缓存与坐标一致性**：通用 SDK、HTTP 与 ZIP 严格读写共享 Middle JSON 2.1，
   PDF/OFD 视觉父框取同页子框的最小外接矩形，主体框必填，截图与派生输出保留主体坐标。
   历史协议兼容仅限定在 Doclib 持久化缓存读取边界（`mineru/doclib/core/middle_json.py`）。
   渲染与导出不得修改原始语义树，也不得依赖已关闭的 PDFium 对象或源文件。
   SQLite 迁移、缓存覆盖、compaction、FTS 索引与冻结分页坐标必须保持原子性与一致。
4. **多硬件并发与生命周期安全**：同一 PDFium 运行时必须经 DocVortex 共享锁访问；
   跨进程只传递字节与物化数据，不传裸句柄。
   自动档位、Windows/Linux llama 自动模式与默认小模型加载统一经 `resolve_runtime_device()` 进程快照；
   ONNX（DirectML/WebGPU）、MPS 与双窗口共享模型实例遵守既有推理锁。
   取消后的迟到结果不得覆写终态；失败清理只释放本实例资源且不得掩盖原始异常。
5. **多入口协议隔离**：Tasks HTTP（`mineru/tasks/contracts.py`）、`file-parse` 与 CLI/Doclib
   各守独立的响应结构与错误模型，不得跨层混用字段；默认选档按 `docs/next/tiers.md` 分入口维护（`file-parse` 委托 Tasks 选档）。
6. **确定性优先与惰性边界（仅约束 `mineru/` 公开库与包边界）**：
   `mineru/` 内部模块使用 relative import，用显式映射替代动态注册，
   禁止运行时改写 `globals()` 等命名空间，公开包边界导出 `__all__`；
   `import` 阶段不得执行配置读取、创建目录、启动服务、下载模型或导入重推理依赖（torch、transformers 等）。
   *此条不约束 `tests/`、`scripts/`、`tools/`。*

## Code Review Rules

本节专为自动 PR Code Review 设定信号门槛与注意力分配策略。

### 优先级与上报门槛

- **只报可核验的 P0 / P1 问题**；默认**抑制纯 P2 细碎建议、风格偏好与推测性重构**。
  若无明确 P0/P1 风险，直接通过，不要为了显得全面而凑评论。
  - **P0（阻塞）**：隐私越界或凭证泄露；数据/缓存/迁移/分页坐标损坏；
    原生崩溃、死锁、漏锁或跨进程句柄误用；取消/异常状态机破坏；
    破坏已发布公开 API/协议/定位符兼容性。
  - **P1（应修）**：真实执行路径上的确定性逻辑错误、静默吞错或核心失败伪装成功、
    显式档位静默降级、资源或子进程生命周期泄漏、
    明显回归主路径解析质量或吞吐的缺陷。
- **大 PR 注意力优先级**：当变更跨越多个模块时，优先深入审查
  **数据库迁移与事务、缓存/索引/坐标一致性、并发锁与设备生命周期、取消与错误传播、跨边界协议变更**，
  而非把评审预算消耗在边缘文本清洗或微小概率边角上。

### 禁止上报（Anti-Noise）

1. **CI / Linter 已覆盖项**：格式化、行宽、import 排序、类型注解风格、ruff 规则不报。
2. **非库代码的作用域误报**：不对 `tests/`（含 `conftest.py`）、`scripts/`、`tools/` 或 CLI 入口脚本
   套用“import 无副作用 / 必须导出 `__all__` / 惰性加载”规则。
3. **极小概率合成反例与过度工程要求**：在任何模块中，禁止针对现实中极难触发的构造输入
   （如手造畸形 TeX 宏/注释/嵌套 `\verb`、故意把合法 PDF 改名成 `.csv` 等）
   要求继续叠补丁、扩展规则表或重写重量级基础模块。
   若发现启发式逻辑已显臃肿，应建议做减法保守退化而非补齐边角。
4. **范围外代码与既定演进**：不对本次未修改的存量代码提重构建议；
   不机械套用文档中的历史表述去否决明确的新能力
   （仅当实际破坏公开契约或用户预期时提示同步文档与测试）。

## 开发与协作命令

- 环境管理使用 **uv**，在项目根目录执行模块与检查：

```bash
uv venv .venv && source .venv/bin/activate
uv pip install -e ".[dev,test]"
.venv/bin/python -m mineru.path.to.submodule
uvx ruff check --select E9,F63,F7,F82 mineru webui/mineru_webui scripts tests  # 改动文件可再跑 uvx ruff check path/to/file.py
.venv/bin/python -m pytest -q tests/unittest/test_sdk_exports.py
```

## GitHub Issue / PR 处理规范

处理 GitHub issue 时，commit message 和 PR body 中不要使用会导致 issue 在 merge 后自动关闭的关键词。

禁止使用：
- `fixes #123` / `fix #123`
- `closes #123` / `close #123`
- `resolves #123` / `resolve #123`

需要关联 issue 时，使用不会自动关闭 issue 的表述：
- `Refs #123`
- `Related to #123`
- `Issue: #123`

## Remote 与推送规范

仓库 remote 布局：

- `origin`：`git@gitea.jiulu.ltd:narrativeos/narrative-operator-MinerU.git`（主远端，push/pull 默认目标）
- `origin-github`：`git@github.com:narrativeos/narrative-operator-MinerU.git`（GitHub 镜像）
- `upstream`：`git@github.com:opendatalab/MinerU.git`（只读上游）

推送规则：

- 日常 `git push` 只推送到 `origin`（gitea）。
- `origin-github` **不自动同步**：仅在用户明确要求时才推送。
- `upstream` 只用于 fetch/merge 上游更新，不推送。

## 需求、设计与修复审阅

本节适用于 issue 分析、PR review、代码审查及日常项目逻辑讨论。审阅目标是判断用户问题应如何解决，不能仅证明某个补丁符合当前实现。

### 先审需求，再审实现

- 分别回答四件事：用户真正要完成什么、这项能力是否应当存在、现有行为是否违背合理需求、提交的方案是否解决了问题。不要把这四个判断合并成“测试通过，所以应该合入”。
- 先还原具体用户、输入、操作、预期产物与失败后果，再判断属于真实缺陷、体验改善、能力扩张，还是尚未裁决的设计取舍。真实缺陷不自动等于必须立即修复。
- 现有代码、测试、文档和 Accepted ADR 是理解历史意图与兼容成本的证据，不是设计必然合理的证明。应同时挑战 PR 的前提和原有逻辑；用户当前明确的产品决策优先于历史约定。
- 对新增或已有能力追问：是否有独立使用场景，能否通过现有接口组合完成，是否重复已有职责，维护成本是否超过收益。允许得出“不增加功能”“收窄、合并或移除入口”的结论，不能默认不断补齐边角行为。
- 对用户的质疑也做独立判断；有证据支持的合理设计应说明理由，不能为了认同质疑而反向接受未经验证的假设。

### 区分症状、根因与责任边界

- 从真实入口追踪调用链、状态、输出和错误传播，区分触发原因、使问题扩大的机制及最终可见症状。缺失原始异常、日志或现场时，应明确未知，不能把最后一条报错当作根因。
- 涉及线程、异步任务、引擎和子进程时，分别检查它们与宿主进程的生命周期：谁感知失效、停止接单、处理在途任务、失效缓存并负责恢复。不能用进程仍存活推断服务可用，也不能让共享库擅自终止整个宿主进程。
- 区分正常的局部回退与全局能力丢失。核心依赖失效后，不能仅靠吞掉异常、重试或更弱后端维持成功状态；是否降级及如何报告必须来自明确的产品语义。
- 文件名、后缀和模式匹配只是线索；需核对实际路径类型、内容签名及容器结构，并验证误判与漏判。复用已有启发式只能证明实现一致，不能证明策略正确。
- 将输入识别、解析有效性和批次失败策略分开讨论。显式文件与目录发现可以采用不同错误策略，但应说明跳过、单项失败、继续处理和全局终止的边界；不能将所有异常静默跳过后报告完整成功。
- 区分渐进阅读、保存当前片段和导出指定范围的完整产物。不要因为选项都叫 format/output，就默认它们应共享字符预算、续读、素材物化与覆盖语义。
- 单文件与批量语义应明确取决于原始输入形态、展开后的数量还是显式模式。已有文件是否可覆盖应结合该语义和用户指定的输出目标判断，不能仅凭文件被覆盖就宣称数据损坏，也不能因当前恰好只有一个输入就隐式改变输出契约。

### 在设计取舍之后选择修复范围

- “最小修复”以需求和职责边界已经合理为前提。应比较维持现状、不修或移除冗余能力、局部修复、统一或重构原有设计；优化整体规则数量、状态复杂度和维护成本，不只比较改动行数。
- 原有设计合理且问题局部时，优先范围明确的修复；原有语义冲突或职责混杂时，先给出设计判断，再选择修复，不能把历史行为一律当作不可挑战的兼容要求。
- 紧急止血与完整治理可以分阶段，但须说明补丁解决什么、仍遗漏什么，以及依赖发布、部署、生命周期接入等完成条件。避免把异常分类补丁等同于根因修复或完整故障恢复。
- 分析可以挑战原设计，实施仍遵守用户授权范围。用户要求只分析或只修指定事项时，不自行改动其他功能；涉及新的产品语义时先陈述依据、取舍与建议，不把讨论中的假设直接写成既定规则。

### 用反例验证结论

- 先按项目实际支持的系统、后端及用户目标确定验收矩阵。Windows 的 LMDeploy 验收以 TurboMind 为支持基线，PyTorch 后端不作为通过条件。故障处理任务应验证失效传播、拒绝接单、任务清理和恢复，不自行扩展成修复所有崩溃根因或打通不受支持组合；额外诊断失败不自动成为发布阻塞项。
- 复现现象后，还要验证“预期行为”本身是否合理；新增测试若只是固定 PR 作者的假设，不能用其失败证明产品必然有缺陷。
- 除正向样例外，优先保留能推翻方案的反例：合法但命名特殊的输入、名称正常的非法输入、单项与批量切换、部分成功、依赖中途失效、混合错误顺序，以及既有正常回退。
- 测试替身应保持真实协议、异常继承、调用顺序及生命周期。核对运行的代码快照和依赖版本；区分静态推断、合成重放、真实解析与真实设备验证。
- 故障注入要核对实际执行阶段，不能用任务的 running 状态代替底层引擎正在推理的证据。区分引擎失效但宿主存活、进程崩溃和测试主动破坏资源；不安全的注入制造出的崩溃不能当作原事故根因，也不能靠放宽断言把另一类恢复算作原场景通过。
- 验收应同时检查报告、完整日志和真实产物。报告成功后仍出现未处理异常、错误被重复记录或只验证了错误的执行阶段，都需要单独调查；已处理的失败不得通过屏蔽日志伪装成正确收尾。
- 测试数量、构建成功和 CI 通过只说明相应验证范围，不能替代需求必要性、方案最优性或完整交付的判断。
- 审阅结论分别交代需求是否成立、现有设计是否应保留、缺陷与优先级、方案评价、替代方案及证据限制；可以明确建议暂缓裁决、仅作止血或重新设计，不强行把每个 PR 归为应接受的小修复。

## Import 规范

mineru 模块内部子模块之间的引用统一使用 **relative import**，不使用 `import mineru.xxx` 形式的绝对导入。

```python
# 正确 — relative import
from .base import DocumentParser
from ..render import RenderMode

# 错误 — 项目内不允许 absolute import 引用自身模块
from mineru.api.base import DocumentParser
from mineru.render import RenderMode
```

只引用外部第三方库时使用 absolute import（如 `from loguru import logger`）。

## 格式化

- 格式化工具：**ruff**
- 保存时自动格式化：开启
- 保存时自动 organize imports：开启
- 行宽：**128**

## Lint 规则

启用的规则集：
- **C** — 复杂度/编码规范 (mccabe, pycodestyle 约定等)
- **E** — pycodestyle 错误
- **F** — pyflakes 检查
- **W** — pycodestyle 警告
- **ANN** — flake8-annotations（类型注解）

忽略的规则：
- **C901** — 函数过复杂（允许必要的复杂函数）
- **ANN204** — 特殊方法（如 `__init__`）不需要返回类型注解
- **ANN401** — 允许使用 `Any` 类型标注

## 编程原则

### 确定性优先

agent 通过静态分析理解代码。避免运行时注册、猴子补丁、`globals()` 等动态模式，使用显式映射。

```python
# 差 — agent 无法静态追踪
registry.register(MyParser)

# 好 — 显式映射
TIER_TO_EFFORT: dict[Tier, Effort] = {
    "flash": "flash",
    "basic": "medium",
    "standard": "high",
    "advanced": "xhigh",
}
```

### 入口一致性

每个模块的 `__init__.py` 必须明确导出 `__all__`，让 agent 能快速获取模块边界。

```python
# mineru/parser/__init__.py
from .base import DocumentParser, ParseResult

__all__ = ["DocumentParser", "ParseResult", "parse", "parse_async"]
```

### 类型优先

公开函数必须有完整类型注解。避免 `**kwargs: Any` 透传内部配置。

```python
# 差 — agent 不知道合法参数
def parse(path, **kwargs): ...

# 好
def parse(
    path: str | Path,
    *,
    tier: Tier = "standard",
    ocr_mode: Literal["auto", "txt", "ocr"] = "auto",
    image_analysis: bool = True,
    page_range: str = "",
) -> ParseResult: ...
```

### 副作用隔离

模块级别不得有隐式副作用（读取环境变量、创建目录、注册 handler 等）。`import` 只应定义符号。

```python
# 差 — import 时执行
os.makedirs(DEFAULT_OUTPUT_DIR, exist_ok=True)

# 好 — 使用时执行
def parse(...):
    Path(output_dir).mkdir(parents=True, exist_ok=True)
```

### 惰性加载

对外 API 层的 `import` 不得触发重依赖（torch、transformers 等）。重依赖应在函数体内按需导入。

```python
# 对外 API 层不触发重依赖；轻依赖（如 doc_analyze 所在的 backend.analyze）
# 可模块顶层导入，重依赖（torch、transformers 等）在函数体内按需导入。
class MinerUParser(DocumentParser):
    def parse(self, path: str | Path, *, page_range: str = "") -> ParseResult:
        from ..model.flash.pdf.document import PDFDocument  # 重依赖惰性加载

        ...
```

## DocVortex 与 MinerU 的文档架构

### 1. 唯一实现归属

`docvortex` 独立拥有原生文档解析、PDF 基础访问与分类、公共文档类型、确定性后处理、素材、七种通用渲染格式和导出实现，不得反向依赖 MinerU。

MinerU 保留 OCR/VLM/Hybrid 推理、模型生命周期、LLM 增强、tier 策略、CLI/API/Gradio/Doclib。通过 DocVortex 公开接口复用能力，不导入其私有实现。

### 2. 路由

`backend/analyze.py:doc_analyze()` 仍是 MinerU 的统一分析门面。只有 `parse_mode="auto"` 调用共享 `PDFDocument.classify()`。

- Flash + txt：使用 DocVortex 的原生 PDF 模型。
- Flash + auto：txt 分类走 DocVortex；ocr 分类走 MinerU 现有 Flash OCR。
- Flash + ocr：直接走现有 Flash OCR。
- 其他 tier：保持已有推理流程，共享 DocVortex 的基础 PDF、类型、后处理和渲染能力。

原生解析不自行追加分类或 OCR 回退。非 PDF 原生格式仍只支持整本解析，PDF 页范围继续采用 `1-5`、`r1`、`all`。

### 3. 协议与类型

`mineru.types` 重新导出 `docvortex.schema` 的文档类型，并保留 MinerU 产品档位类型。

共享文档协议是带 `schema` 身份的版本 2.0（Python 属性名为 `schema_id`，JSON 序列化键为 `schema`）。MinerU 直接消费共享类型：`ParseResult` 持有 `MiddleJson` 读写，不维护独立的协议封装层。MinerU 通过 `extensions["mineru"]` 记录实际执行的 `tier` 与 `parse_mode`，由 `mineru.integrations.docvortex.MinerUMetadata` 严格校验（`extra="forbid"`，不接受其他字段，没有 `effort`、`mineru_version` 字段）；生产者版本位于 `metadata.producer.version`。

历史协议兼容限定在 Doclib 持久化缓存的读取边界（`mineru.doclib.core.middle_json.read_cached_middle_json`），不扩展为通用 SDK/API 的兼容承诺；3.4.5 旧页面转换由 `mineru.backend.postprocess.legacy_schema_adapter` 在该边界内维护。协议细节以 `docs/next/middle-json/` 为唯一参考，兼容行为对应测试为 `tests/unittest/test_doclib_legacy_schema_adapter.py`。产品字段校验和旧结果兼容均归 MinerU，DocVortex 不提供兼容模块或旧路径别名。不要为旧底层构造参数增加动态兼容别名。

ModelJson 仍保存 raw pages 与 page_index_map；MiddleJson 仍保存有序 PageInfo 数组。PageInfo 只有 page_idx 与 blocks。Block/InlineSpan 的现有语义、几何和父子约束保持不变；自然语言 InlineSpan 不携带字体或几何信息。

### 4. 后处理与渲染

DocVortex 的确定性后处理独立构造有效 MiddleJson。`mineru.backend.postprocess.document` 在其后显式执行 MinerU 的可选 LLM 增强。

`mineru.render` 保留九种输出：Content List V1/V2 实现及专用选项归属 MinerU，其余七种 renderer 和通用选项来自 DocVortex。两边各自定义 RenderFormat，RenderMode 与共享文档类型仍复用。Content List 通过 `docvortex.render.fragments` 调用共享片段能力，不导入私有实现。公式定界符等宿主配置显式传入，不让 DocVortex 读取 MinerU 配置。

九种输出为 Markdown、HTML、LaTeX、DOCX、EPUB、PDF、Structured Content、Content List V1/V2。LaTeX/EPUB/PDF/Content List 的低层能力不自动扩展所有产品入口。PDF 输出布局由 `PdfLayout` 控制：`AUTO`（默认，有几何信息时保留原始布局，缺失时回退语义重排）、`ORIGINAL`（仅原始布局）、`REFLOW`（仅语义重排）。

文件写出属于 `docvortex.export`；语义类型不再提供文件导出方法。结果包保存中间协议和物化素材，渲染不依赖已关闭的 PDFium 对象或源文件，也不修改原始语义树。

### 5. PDF 与依赖方向

PDF 字符、片段、行和矩形类型由 DocVortex 维护；项目不再依赖 pdftext，也没有其 0.6/0.7 运行时分支。pypdfium2 最低版本为 5.10.1，DocVortex 约束为 `<6`，MinerU 安装时共同遵守该范围。

访问同一 PDFium 运行时必须使用 DocVortex 的共享锁及资源管理。跨进程传递字节和物化数据，不传递裸句柄。

- DocVortex：schema/foundation → document/content → analyzers/postprocess/render/export → api/result。
- MinerU：共享 DocVortex 能力 → model/backend → parser/kit/doclib/cli。
- `model/runtime` 继续负责 MinerU 设备、显存、ONNX 与本地模型生命周期；`model/registry.py`、`model/download.py` 保持产品模型管理职责。
- 已迁移的 Flash、通用后处理、renderer 私有目录及共享 leaf utilities 不在 MinerU 中保留第二份实现。

## 上游权益与署名规范

本仓库是 `opendatalab/MinerU` 的 fork，写作与实现都要同时做到「说清自己的价值」和「承认上游的权益」。

- 上游代码继续适用 MinerU 开源许可协议；fork 的增量与上游一同在同一协议下分发，**不主张对上游代码的权利、不重新授权、不改动 `LICENSE.md` 的附加条款**。`LICENSE.md` 的版权行归 MinerU Team，不得替换成本仓库。
- 许可条款、Middle JSON 协议与公共 API 的解释权归上游。文档描述行为时区分「MinerU（上游）行为」与「fork 行为」，不要把 fork 的实现写成上游行为；有意差异记进 `docs/next/upstream-behavior-review.md`。
- 归属与标识文案的唯一来源是 `mineru/licensing.py`（`LICENSE_URL` / `UPSTREAM_REPO_URL` / `FORK_REPO_URL` / `ATTRIBUTION_*`）。新增在线服务入口（WebUI、HTTP 服务、桌面端、监控页等）时必须从那里取标识并出现在界面或公开文档中，禁止在各入口自写一份文案。
- 再分发必须带 `LICENSE.md` 与 `NOTICE`；`NOTICE` 保留上游与第三方署名，新增 vendored 资源时同步补一段第三方声明。
- fork 自有模块（`mineru/queue`、`mineru/translate`、`mineru/monitor`、`mineru/parser/jobs_*`、`mineru/licensing.py`、`desktop/` 等）的缺陷由本仓库负责，issue 与 PR 不要提到上游；符合上游方向的改进可回流，回流时在 PR 中说明与 MinerU 的关系。
- 防回归：`tests/unittest/test_licensing_compliance.py` 检查条款完整、入口标识存在、fork 声明同时含上游署名与增量清单。改动上述任一文件后必须跑它。
