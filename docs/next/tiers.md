# 解析档位与选择入口

事实来源：`mineru/types.py` 的显式选择顺序、`mineru/parser/tier.py` 的 effort 映射、
`mineru/filetypes.py` 的文件类型边界，以及各入口的调用代码。

| tier | effort | 执行用途 |
|---|---|---|
| flash | flash | 原生解析或 Flash OCR |
| basic | medium | 小模型推理 |
| standard | high | 小模型与 VLM |
| advanced | xhigh | 复用 Standard 模型，增加推理投入 |

基础包已经提供 ONNX 与 llama.cpp；Basic 不要求额外安装 Torch。
非 PDF 原生格式使用 DocVortex，与 PDF 推理档位不是同一种实现；不承诺 Flash 对原生格式的质量总是最低。

PDF 的 `auto` **按页选分支**（ADR-0042）：整页位图且没有文字层的页走 OCR 分支，其余页保持原有分支。
Flash 是两条代码路径之间的切换（原生解析 ↔ Flash OCR）；Basic / Standard / Advanced 是同一趟推理按窗口
切换 `txt`/`ocr` 配置，不额外加载模型。显式 `ocr_mode=txt|ocr` 整本字面执行，不按页切换。每页实际跑了
哪条分支记在 `middle_json` 的 `extensions.mineru_pdf_pages`，文档级 `extensions.mineru` 只记整本分类结果。
注意 Standard / Advanced 的 `txt` 分支含逐行内联公式切片的 VLM 识别，比 `ocr` 贵数倍；按页分支因此不省
时间，买的是还原度。

Standard / Advanced 在 PDF 文本模式（`txt`，包括 `auto` 分类为文本的文档）中，
使用 VLM 的 Text Recognition 识别最终表格外的行内公式切片。纯文本直接回填正文，
带公式定界符的响应拆成文本与行内公式；不会强制把可用 Unicode 表达的内容转成 LaTeX。
单个切片识别失败、返回空内容或残缺公式定界符时，仅该切片回退 MFR，并记录告警；
回退仍无有效结果时报告错误。取消、引擎死亡和程序契约错误不触发此回退。
Basic 继续使用 MFR；Standard / Advanced 的 OCR 模式继续由 VLM 识别正文，
表内内容和行间公式沿用原有识别流程。跨行检测框及字体样式不由此切片识别策略修复。

## 各入口的默认选择

| 场景 | 当前规则 |
|---|---|
| 直接 Python `parse` / `MinerUParser` | 默认 standard，不接受 `tier=None/auto`；原生格式实际输出 flash/txt |
| 本地 `mineru-kit parse` | PDF/图片默认 standard；原生单文件未指定 tier 时使用 flash，显式质量档位报错；批量中的原生文件归一为 flash |
| Tasks、HTTP SDK、file-parse | PDF/图片按 standard → basic → flash → advanced；仅有 Advanced 时默认选中它；原生文件固定 flash |
| Gradio 初始档位 | 与 Tasks 使用同一选择函数；外部 API 模式依据 `/v1/tiers` |
| Doclib 主动质量解析 | PDF/图片按 standard → basic，缺少可用默认档位则报错；显式档位和规则另行校验 |
| Doclib 已缓存结果读取 | 未指定 tier 时选可读的 advanced → standard → basic；不自动新建解析 |
| Doclib parsing rule 未指定 tier | standard → basic → flash；与主动质量解析不同 |

不要把 HTTP SDK 的 `None` 语义套用到直接 Python parser。Tasks 的 `null` 表示省略，file-parse multipart 应省略字段。
显式 PDF/图片档位不受服务支持时返回错误。原生格式、纯文本读取和缓存读取的具体入口边界见
[SDK 档位](sdk/tiers-errors.md)、[Tasks](https://opendatalab.github.io/MinerU/zh/usage/tasks/) 与 [CLI](cli/README.md)。

## 服务启动上限

`api-server --tier` 与 WebUI 的 `--tier` 控制最高开放档位并包含较低档位。
standard 不包含 advanced；Python `create_app(tiers=...)` 则保留精确集合。
启动集合与每次请求默认档位分开，`auto` 不是解析请求的第五个档位。

自动推荐采用有效小模型后端实际选择的 GPU／CPU：GPU 开放全部四档；CPU 可用逻辑核至少 12
开放到 Standard，4–11 核到 Basic，不足 4 核到 Flash。推荐不以显存容量作门槛。
Torch 路径不调用 ONNX 校准；ONNX 使用已有设备选择、缓存与适用的性能校准。
显式上限跳过自动推荐，依赖预检和模型准备仍各自生效。`tier` 与 `tiers` 都未声明才会
跑本次启动校准；不想在启动时做推断的写 `--tier standard` 等显式上限即可。

依赖预检与模型预加载看**实际开放的档位**（`model_tier_for_server_tiers`），不看服务级上限：
只开放 flash 时不预检 VLM、不预加载 Hybrid 模型。模型预热也不读 `--language`——表格模型
的缓存键写死 `lang="ch"`，拿启动语言去暖只会暖到一个运行时永远不会要的变体；`--language`
仍被接受并校验，OCR 语言在请求级表达。

`hardware detect` 共享推荐逻辑，`hardware info` 只读诊断。细节见
[硬件命令](cli/mineru-kit-hardware.md)、[ONNX 设备策略](onnx-device.md)。

## 数据、模型与隐私

结果记录实际 `extensions.mineru.tier/parse_mode`，生产者版本在 metadata；不能记录伪质量档位。
Standard/Advanced 共用部署模型，Advanced 没有独立下载档位。
小模型后端与 VLM 引擎独立配置，远程 VLM 也不自动扩大服务开放档位。
Doclib 的 remote 授权、直接 API SDK 的目标地址和远程 VLM 配置分别生效，不相互替代。

### 文字层还原实测（45 页年鉴混合子集）

用 `scripts/probe_recall_v2.py`（与顺序无关的字符袋还原率）实测：

| tier | 有文字层页的还原率 | 位图页产出 | 秒 |
| --- | --- | --- | --- |
| flash | 99.9% | 14,670 字 | 19.8 |
| basic | 75.5% | 14,670 字 | 12.1 |
| standard | 53.0% | 14,891 字 | 50.8 |

`auto` 已按页选分支，但 medium+ 的 `txt` 分支仍然是 VLM 重新识别，不是直接采用 PDF 自带文字层；
因此**以文本保真为目标时选 flash**。需要公式、表格与结构还原时再选 standard/advanced，并接受文字层字符减少。
### 档位选择规则

按目标选档，不按「越贵越好」：

| 目标 | 选档 | 依据（45 页混合年鉴实测，`scripts/probe_recall_v2.py`） |
| --- | --- | --- |
| 文本保真优先（正文、检索、FTS） | `flash` + `ocr_mode=auto` | 文字层页还原 **99.9%**，且比 standard 快约 2.5× |
| 公式、表格、结构还原 | `standard`（必要时 `advanced`） | 文字层页还原 **53.0%**：VLM 档是**重新识别**文字，不是采用文字层 |
| 只做分类/预览 | `flash` | 位图页 OCR 三档产出相当（14,670 / 14,670 / 14,891 字） |

`ocr_mode=auto` 已按页选分支，但 medium+ 的 `txt` 分支仍是 VLM 重新识别；要让 medium+ 在
文字层页直接采用文字层，属于改 VLM 档语义，需要新 ADR（见 `backlog.md` D-21）。
Doclib 不能指定 `ocr_mode`，以文本为目标时应显式选 `tier=flash`（见 ADR-0043）。
