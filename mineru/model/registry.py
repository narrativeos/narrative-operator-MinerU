# Copyright (c) Opendatalab. All rights reserved.
"""模型仓库目录、具名资源路径与部署档位映射。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..types import DEPLOYMENT_TIERS, DeploymentTier
from .download import MODEL_COMPLETE_MARKER, DownloadMode, ModelPath, ModelRepo, model_path_exists

if TYPE_CHECKING:
    from ..config import VlmConfig


MINERU_4_MODELS_TORCH = ModelRepo(
    name="MinerU-4.5_models_torch",
    has_release_manifest=True,
    download_mode="required_paths",
    repos={
        "huggingface": "opendatalab/MinerU-4.5_models_torch",
        "modelscope": "OpenDataLab/MinerU-4.5_models_torch",
    },
    paths={
        "pp_doclayout_v4": "Layout/PP-DocLayoutV4",
        "pp_formulanet_plus_m": "MFR/pp_formulanet_plus_m_lite",
        "ocr_det": "OCR/paddleocr/ch_PP-OCRv6_tiny_det_infer.safetensors",
        "table_det": "OCR/paddleocr/ch_PP-OCRv6_small_det_infer.safetensors",
        "ocr_rec": "OCR/paddleocr/ch_PP-OCRv6_small_rec_infer.safetensors",
        "seal_det": "OCR/paddleocr/seal_PP-OCRv4_det_infer.safetensors",
        "lynxtsr_splitter": "Table/LynxTSR/eyes_splitter.onnx",
        "lynxtsr_head": "Table/LynxTSR/head.onnx",
        "unet_structure": "Table/unet.onnx",
    },
)

MINERU_2_5_PRO_2605_1_2B = ModelRepo(
    name="MinerU2.5-Pro-2605-1.2B",
    repos={
        "huggingface": "opendatalab/MinerU2.5-Pro-2605-1.2B",
        "modelscope": "OpenDataLab/MinerU2.5-Pro-2605-1.2B",
    },
)

# ONNX 小模型归属同一个仓库，表格文件与 Torch 仓库逐字节一致。
MINERU_4_MODELS_ONNX = ModelRepo(
    name="MinerU-4.5_models_onnx",
    has_release_manifest=True,
    download_mode="required_paths",
    repos={
        "huggingface": "opendatalab/MinerU-4.5_models_onnx",
        "modelscope": "OpenDataLab/MinerU-4.5_models_onnx",
    },
    paths={
        "pp_doclayout_v4": "Layout/PP-DocLayoutV4/inference.onnx",
        "pp_doclayout_v4_config": "Layout/PP-DocLayoutV4/inference.yml",
        "ocr_det": "OCR/paddleocr/ch_PP-OCRv6_tiny_det_infer.onnx",
        "ocr_det_config": "OCR/paddleocr/ch_PP-OCRv6_tiny_det_inference.yml",
        "table_det": "OCR/paddleocr/ch_PP-OCRv6_small_det_infer.onnx",
        "table_det_config": "OCR/paddleocr/ch_PP-OCRv6_small_det_inference.yml",
        "ocr_rec": "OCR/paddleocr/ch_PP-OCRv6_small_rec_infer.onnx",
        "ocr_rec_config": "OCR/paddleocr/ch_PP-OCRv6_small_rec_inference.yml",
        "seal_det": "OCR/paddleocr/seal_PP-OCRv4_det_infer.onnx",
        "seal_det_config": "OCR/paddleocr/seal_PP-OCRv4_det_inference.yml",
        "pp_formulanet_plus_m": "MFR/pp_formulanet_plus_m_lite",
        "lynxtsr_splitter": "Table/LynxTSR/eyes_splitter.onnx",
        "lynxtsr_head": "Table/LynxTSR/head.onnx",
        "unet_structure": "Table/unet.onnx",
    },
)

# PP-OCRv6 medium 识别：官方导出的服务器档权重，仅在设备决策选中 medium 时按需下载。
# 与 MinerU 自有仓库同层独立，不改动现有 torch/onnx 仓库的必需路径清单。
PP_OCR_V6_MEDIUM_REC_TORCH = ModelRepo(
    name="PP-OCRv6_medium_rec_safetensors",
    download_mode="required_paths",
    repos={
        "huggingface": "PaddlePaddle/PP-OCRv6_medium_rec_safetensors",
        "modelscope": "PaddlePaddle/PP-OCRv6_medium_rec_safetensors",
    },
    paths={"rec": "model.safetensors", "rec_config": "inference.yml"},
)

PP_OCR_V6_MEDIUM_REC_ONNX = ModelRepo(
    name="PP-OCRv6_medium_rec_onnx",
    download_mode="required_paths",
    repos={
        "huggingface": "PaddlePaddle/PP-OCRv6_medium_rec_onnx",
        "modelscope": "PaddlePaddle/PP-OCRv6_medium_rec_onnx",
    },
    paths={"rec": "inference.onnx", "rec_config": "inference.yml"},
)

# 与 medium 识别成对的检测模型：medium 档位启用时 det/rec 一起切换，
# 避免 tiny det 的漏检卡住 medium rec 的精度收益。
PP_OCR_V6_MEDIUM_DET_TORCH = ModelRepo(
    name="PP-OCRv6_medium_det_safetensors",
    download_mode="required_paths",
    repos={
        "huggingface": "PaddlePaddle/PP-OCRv6_medium_det_safetensors",
        "modelscope": "PaddlePaddle/PP-OCRv6_medium_det_safetensors",
    },
    paths={"det": "model.safetensors", "det_config": "inference.yml"},
)

PP_OCR_V6_MEDIUM_DET_ONNX = ModelRepo(
    name="PP-OCRv6_medium_det_onnx",
    download_mode="required_paths",
    repos={
        "huggingface": "PaddlePaddle/PP-OCRv6_medium_det_onnx",
        "modelscope": "PaddlePaddle/PP-OCRv6_medium_det_onnx",
    },
    paths={"det": "inference.onnx", "det_config": "inference.yml"},
)

# 公式识别 plus-L：官方 safetensors 导出（约 182M 参数），目录内另有官方
# inference.yml 提供 PostProcess 字典与 768 预处理参数。
PP_FORMULA_NET_PLUS_L_TORCH = ModelRepo(
    name="PP-FormulaNet_plus-L_safetensors",
    download_mode="required_paths",
    repos={
        "huggingface": "PaddlePaddle/PP-FormulaNet_plus-L_safetensors",
        "modelscope": "PaddlePaddle/PP-FormulaNet_plus-L_safetensors",
    },
    paths={"mfr_weights": "model.safetensors", "mfr_config": "inference.yml"},
)

# llama.cpp 使用 GGUF 主模型与多模态投影文件。
MINERU_2_5_PRO_2605_1_2B_GGUF = ModelRepo(
    name="MinerU2.5-Pro-2605-1.2B-GGUF",
    repos={
        "huggingface": "jinzhenj/MinerU2.5-Pro-2605-1.2B-GGUF",
        "modelscope": "jinzhenj/MinerU2.5-Pro-2605-1.2B-GGUF",
    },
    paths={
        "main": "MinerU2.5-Pro-2605-1.2B-Q8_0.gguf",
        "mmproj": "mmproj-MinerU2.5-Pro-2605-1.2B-Q8_0.gguf",
    },
)

MODEL_REPOS: tuple[ModelRepo, ...] = (
    MINERU_4_MODELS_TORCH,
    MINERU_4_MODELS_ONNX,
    MINERU_2_5_PRO_2605_1_2B,
    MINERU_2_5_PRO_2605_1_2B_GGUF,
    PP_OCR_V6_MEDIUM_REC_TORCH,
    PP_OCR_V6_MEDIUM_REC_ONNX,
    PP_OCR_V6_MEDIUM_DET_TORCH,
    PP_OCR_V6_MEDIUM_DET_ONNX,
    PP_FORMULA_NET_PLUS_L_TORCH,
)

MODEL_REPOS_BY_NAME: dict[str, ModelRepo] = {repo.name: repo for repo in MODEL_REPOS}


_SMALL_MODEL_REPOS: dict[str, ModelRepo] = {
    "onnx": MINERU_4_MODELS_ONNX,
    "torch": MINERU_4_MODELS_TORCH,
}
_VLM_MODEL_REPOS: dict[str, ModelRepo] = {
    "llama-cpp": MINERU_2_5_PRO_2605_1_2B_GGUF,
    "vllm": MINERU_2_5_PRO_2605_1_2B,
    "lmdeploy": MINERU_2_5_PRO_2605_1_2B,
    "mlx": MINERU_2_5_PRO_2605_1_2B,
}


def small_model_repo(backend: str | None = None) -> ModelRepo:
    """独立选择小模型仓库，不读取 VLM 引擎或其权重格式。"""
    from .runtime.device_state import resolve_model_backend

    return _SMALL_MODEL_REPOS[resolve_model_backend(backend)]


def vlm_model_repo(engine: str | None = None) -> ModelRepo:
    """根据实际 VLM 引擎选择 GGUF 或原始权重仓库。"""
    from .vlm.selector import resolve_vlm_engine

    return _VLM_MODEL_REPOS[resolve_vlm_engine(engine)]


def get_model_repo(name: str) -> ModelRepo:
    """按公开仓库名返回注册项，并明确提示已失效的旧名称。"""
    try:
        return MODEL_REPOS_BY_NAME[name]
    except KeyError as exc:
        available = ", ".join(MODEL_REPOS_BY_NAME)
        raise ValueError(f"Unsupported model repo '{name}'. Available repos: {available}.") from exc


def validate_model_tier(tier: str) -> DeploymentTier:
    """校验部署档位并返回规范名称。"""
    normalized = tier.strip().lower()
    if normalized in DEPLOYMENT_TIERS:
        return normalized  # type: ignore[return-value]
    supported = ", ".join(DEPLOYMENT_TIERS)
    raise ValueError(f"Unsupported model tier '{tier}'. Supported model tiers: {supported}.")


def model_repos_for_tier(
    tier: str,
    *,
    small_backend: str | None = None,
    vlm_engine: str | None = None,
    vlm_config: VlmConfig | None = None,
) -> tuple[ModelRepo, ...]:
    """组合档位需要的资源；远程 VLM 不要求本地权重，显式引擎可覆盖远程配置。"""
    from ..config import get_config

    resolved_tier = validate_model_tier(tier)
    if vlm_engine is not None:
        from .vlm.selector import resolve_vlm_engine

        # basic 不加载 VLM，但仍拒绝模型管理命令中的非法显式引擎名称。
        vlm_engine = resolve_vlm_engine(vlm_engine)
    repos = (small_model_repo(small_backend),)
    settings = vlm_config if vlm_config is not None else get_config().model.vlm
    if resolved_tier == "standard" and (vlm_engine is not None or not settings.server_url):
        repos += (vlm_model_repo(vlm_engine if vlm_engine is not None else settings.engine),)
    return repos


def model_repo_names() -> tuple[str, ...]:
    """返回 CLI 可用的仓库名称。"""
    return tuple(MODEL_REPOS_BY_NAME)


__all__ = [
    "MINERU_2_5_PRO_2605_1_2B",
    "MINERU_2_5_PRO_2605_1_2B_GGUF",
    "MODEL_COMPLETE_MARKER",
    "MODEL_REPOS",
    "MODEL_REPOS_BY_NAME",
    "DownloadMode",
    "ModelPath",
    "ModelRepo",
    "MINERU_4_MODELS_TORCH",
    "MINERU_4_MODELS_ONNX",
    "PP_OCR_V6_MEDIUM_DET_ONNX",
    "PP_OCR_V6_MEDIUM_DET_TORCH",
    "PP_OCR_V6_MEDIUM_REC_ONNX",
    "PP_OCR_V6_MEDIUM_REC_TORCH",
    "PP_FORMULA_NET_PLUS_L_TORCH",
    "small_model_repo",
    "vlm_model_repo",
    "get_model_repo",
    "model_path_exists",
    "model_repo_names",
    "model_repos_for_tier",
    "validate_model_tier",
]
