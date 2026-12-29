# OmniDocBench v1.7 回归门

把 [OmniDocBench](https://github.com/opendatalab/OmniDocBench) v1.7 接成 MinerU 解析面的
回归基准，裁决 OQ-R-003（回归框架选型）。背景与 ROI 排序见知识库调研报告
`jiulu-knowledge/Research/2026-12-16-ocr-structure-survey.md`（调研报告不进仓）。

榜单基线：**MinerU-Pipeline Overall 86.47**（文本编辑距离 0.055 / 表格 TEDS 81.88 /
公式 CDM 83.07 / 阅读序编辑距离 0.153），口径为全量 1651 页、无 filter、
`quick_match` 匹配，Overall = `((1−TextEd)×100 + TEDS + CDM)/3`。

## 评测资产

| 资产 | 位置 | 口径 |
|---|---|---|
| 评测代码 | `data/` 外置：GitHub `opendatalab/OmniDocBench` main（clone 即可，不入库） | `omnidocbench-eval`，Python ≥3.10 <3.12 |
| GT 标注 | HuggingFace `opendatalab/OmniDocBench` @ `aa1ee96d`，`OmniDocBench.json` sha256 `a45cd84b…` | 1651 页 v1.7 全量 |
| 页面图像 | 同上仓 `images/`，~900MB，不入库 | `download_assets.py` 拉取并写 sha 锁 |
| 冻结子集 | `subset/manifest.json`（入库）+ `subset/OmniDocBench_subset.json` | 126 页分层抽样，seed=20261216 |

**子集抽样口径**（manifest 里也有）：按 `page_attribute.subset × language` 比例分层
（覆盖 v1.7 全部 4 个 subset 档与全部语言），逐层按 `image_path` 排序后用
`random.Random(seed)` 确定性抽取；再确定性补足「含表格页 ≥ 30、含公式页 ≥ 30」
保底（实际 37 / 30）。难度分布继承全集，不做加权。同 seed + 同 GT 必得同一子集。

`data/` 目录不入库；`subset/manifest.json` 入库，作为冻结口径的唯一记录。

## 用法

两阶段分离：解析（GPU 机、MinerU 环境）与打分（任一 3.10–3.11 环境的
`omnidocbench-eval`）。所有命令在 `eval/omnidocbench/` 下运行。

```bash
# 0) 资产：GT + 图像（国内/无 HF 直连时用 --endpoint https://hf-mirror.com）
python download_assets.py --data-dir data            # 全量
python download_assets.py --data-dir data --subset   # 仅子集 126 页

# 1) 解析：MinerU basic 档（本地小模型链路 = 榜单 MinerU-Pipeline 对应物）
#    断点续跑：已有 <stem>.md 的页自动跳过，--force 重跑
python run_eval.py parse --data-dir data --tier basic --scope subset
python run_eval.py parse --data-dir data --tier basic --scope full

# 2) 打分 + 回归门
python run_eval.py score --data-dir data \
  --eval-python <odbeval-venv>/bin/python \
  --eval-repo <OmniDocBench 仓路径> \
  --gate baseline.json          # 分项 ≥ 基线 − 容忍度，FAIL 时退出码 1
```

容忍度默认：`overall −0.5`、`table_teds −1.0`、`formula_cdm −1.0`、
`text_edit +0.005`、`reading_order_edit +0.005`；`--tol key=值,…` 覆盖。

每张分数表自动带标注：基准名称 + 版本 + 来源仓 + 数据 sha256 + pipeline 版本/commit
（`benchmark.py` 是唯一来源）。

## 环境要求

- 解析侧：MinerU 仓可安装环境（`.venv` + `pip install -e .` 即可，basic 档走
  ONNX，不强制 torch）。模型下载自动回退 ModelScope。
- 打分侧：`omnidocbench-eval` 要求 Python ≥3.10 <3.12（MinerU 侧 3.11 兼容，
  故解析/打分可同版本但建议分环境，评测器钉了 numpy 1.24 等旧版）。
- CDM 分项需要 LaTeX 环境（pdflatex + ImageMagick `magick` + CJK 字体）。缺失时
  CDM 报错归零，其余三项照常出分——报告与门判定会标注。
- **pdflatex 必须可用且完整**：评测器按 `CDM_TEXLIVE_ROOT`/`CDM_PDFLATEX` 等环境变量
  → PATH 顺序解析 pdflatex。残缺的 pdflatex（如 conda 打包缺 `latex.ltx`）不会报错，
  而是把每条公式渲染成空白、CDM 全样本静默 0 分。多套 TeX 共存时显式设
  `CDM_TEXLIVE_ROOT` 指向完整安装（复测机为 `/home/jiulu/texlive/2026`），
  并在跑分前用 gt-vs-gt 对照样例自检（应得 1.0）。

## 回归基准（复测后钉定）

见 `baseline.json`：`leaderboard` 是官方榜口径，`reproduced` 是同口径全量复测
记录（全量门禁的自洽基准），`gate_baseline` 是同环境对冻结 126 页子集的复测分
（CI 子集抽查的对照物）。`--gate baseline.json` 按报告 scope 自动选对照：
subset 报告 → `gate_baseline`，full 报告 → `reproduced`。复测过程与口径差异见
知识库 `jiulu-knowledge/Research/2026-12-16-omnidocbench-gate.md`。