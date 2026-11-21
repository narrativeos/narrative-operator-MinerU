"""
Author: Future Meng futuremeng@gmail.com
Date: 2026-05-20 10:02:55
LastEditors: Future Meng futuremeng@gmail.com
LastEditTime: 2026-06-26 11:47:39
FilePath: /narrative-operator-MinerU/mineru/model/vlm/vllm_server.py
Description: 这是默认设置,请设置`customMade`, 打开koroFileHeader查看配置 进行设置: https://github.com/OBKoro1/koro1FileHeader/wiki/%E9%85%8D%E7%BD%AE
"""

# Copyright (c) Opendatalab. All rights reserved.
import os
import sys

from loguru import logger

from ...model.registry import MINERU_2_5_PRO_2605_1_2B
from ...model.vlm.engine_utils import (
    enable_custom_logits_processors,
    ensure_vllm_transformers_compatibility,
    mod_kwargs_by_device_type,
    set_default_gpu_memory_utilization,
)
from ...model.vlm.idle_sleep import MIDDLEWARE_IMPORT_PATH


def _idle_sleep_disabled_reason() -> str | None:
    """返回不休眠的原因；``None`` 表示本次启动接入空闲休眠。"""
    if os.getenv("MINERU_VLM_IDLE_SLEEP", "").strip().lower() in {"0", "false", "no", "off"}:
        return "MINERU_VLM_IDLE_SLEEP is off"
    if _is_mac_cpu_mode():
        # vLLM 在 macOS 上可能默默退回 CPU 平台，sleep 语义在 CPU 后端上没有验过。
        return "macOS CPU mode"
    if os.getenv("MINERU_VLLM_DEVICE", "").strip():
        # 非 CUDA 加速卡走 mod_kwargs_by_device_type 的特殊配置，显存回收路径未验证。
        return f"non-CUDA device (MINERU_VLLM_DEVICE={os.environ['MINERU_VLLM_DEVICE']})"
    return None


def _is_mac_cpu_mode() -> bool:
    """Check if running on macOS without GPU acceleration (CPU mode).

    On macOS, even if vllm_metal is installed, it may not work properly
    with certain vLLM versions, causing vLLM to fall back to CPU platform.
    """
    if sys.platform != "darwin":
        return False
    # 用户用 VLLM_PLATFORM 显式选了 metal 时，说明 vllm_metal 已接管，不再按 CPU 处理。
    if os.environ.get("VLLM_PLATFORM", "") == "metal":
        return False
    # 否则保守当作 CPU 模式：版本不兼容时 vLLM 会静默退回 CPU。
    return True


def main() -> None:
    """先检查依赖兼容性，再下载模型并启动独立 vLLM 服务。"""
    try:
        ensure_vllm_transformers_compatibility()
    except RuntimeError:
        raise SystemExit(1) from None

    from vllm.entrypoints.cli.main import main as vllm_main

    args = sys.argv[1:]

    has_port_arg = False
    has_gpu_memory_utilization_arg = False
    has_logits_processors_arg = False
    has_max_num_batched_tokens_arg = False
    has_sleep_mode_arg = False
    has_middleware_arg = False
    model_path = None
    model_arg_indices = []

    # 检查现有参数
    for i, arg in enumerate(args):
        if arg == "--port" or arg.startswith("--port="):
            has_port_arg = True
        if arg == "--gpu-memory-utilization" or arg.startswith("--gpu-memory-utilization="):
            has_gpu_memory_utilization_arg = True
        if arg == "--logits-processors" or arg.startswith("--logits-processors="):
            has_logits_processors_arg = True
        if arg == "--max-num-batched-tokens" or arg.startswith("--max-num-batched-tokens="):
            has_max_num_batched_tokens_arg = True
        if arg == "--enable-sleep-mode" or arg.startswith("--enable-sleep-mode="):
            has_sleep_mode_arg = True
        if arg == "--middleware" or arg.startswith("--middleware="):
            has_middleware_arg = True
        if arg == "--model":
            if i + 1 < len(args):
                model_path = args[i + 1]
                model_arg_indices.extend([i, i + 1])
        elif arg.startswith("--model="):
            model_path = arg.split("=", 1)[1]
            model_arg_indices.append(i)

    # 从参数列表中移除 --model 参数
    if model_arg_indices:
        for index in sorted(model_arg_indices, reverse=True):
            args.pop(index)

    custom_logits_processors = enable_custom_logits_processors()

    # 添加默认参数
    if not has_port_arg:
        args.extend(["--port", "30000"])
    if not has_gpu_memory_utilization_arg:
        gpu_memory_utilization = str(set_default_gpu_memory_utilization())
        args.extend(["--gpu-memory-utilization", gpu_memory_utilization])
    if not model_path:
        model_path = str(MINERU_2_5_PRO_2605_1_2B.ensure())
    if (not has_logits_processors_arg) and custom_logits_processors:
        args.extend(["--logits-processors", "mineru_vl_utils:MinerULogitsProcessor"])

    # 空闲休眠：显存在握着它的那个进程里归还（ADR-0045）。两个参数缺一不可，只要没被显式
    # 给过就不重复追加；调用方自己给了 --middleware 就以调用方为准，不强行接管。
    disabled_reason = _idle_sleep_disabled_reason()
    if disabled_reason is not None:
        logger.info(f"VLM idle sleep is off: {disabled_reason}")
    else:
        if not has_sleep_mode_arg:
            args.append("--enable-sleep-mode")
        if not has_middleware_arg:
            args.extend(["--middleware", MIDDLEWARE_IMPORT_PATH])

    # On macOS CPU mode, vLLM defaults to max_num_batched_tokens=2048 which is too small
    # for the model's max_model_len=8192. Set it to match max_model_len.
    if _is_mac_cpu_mode() and not has_max_num_batched_tokens_arg:
        args.extend(["--max-num-batched-tokens", "8192"])
        logger.info("macOS CPU mode detected, setting max_num_batched_tokens=8192")

    args = mod_kwargs_by_device_type(args, vllm_mode="server")

    # 重构参数，将模型路径作为位置参数
    sys.argv = [sys.argv[0]] + ["serve", model_path] + args

    if os.getenv("OMP_NUM_THREADS") is None:
        os.environ["OMP_NUM_THREADS"] = "1"

    # 启动vllm服务器
    print(f"start vllm server: {sys.argv}")
    vllm_main()


if __name__ == "__main__":
    main()
