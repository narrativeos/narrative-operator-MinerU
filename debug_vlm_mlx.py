#!/usr/bin/env python
"""
VS Code Debug Entry for MinerU VLM Server, mlx engine (macOS arm64)
Bypasses typer CLI to allow proper debugging with breakpoints.
Usage: In VS Code, use "Debug MinerU VLM Server (mlx)" launch configuration.
"""
import os
import sys

# Force unbuffered output
os.environ["PYTHONUNBUFFERED"] = "1"
sys.stdout = sys.stderr

# Read configuration from environment variables or use defaults
os.environ.setdefault("MINERU_MODEL_SOURCE", "modelscope")
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
os.environ.setdefault("TORCH_CUDNN_V8_API_DISABLED", "1")


def main():
    """Direct entry point for debugging the mlx VLM server without typer."""
    from loguru import logger

    # Configuration from environment
    host = os.environ.get("MINERU_VLM_HOST", "0.0.0.0")
    port = int(os.environ.get("MINERU_OPENAI_PORT", "8402"))

    logger.info(f"Starting MinerU VLM Server (mlx) on {host}:{port}")

    from mineru.kit.vlm_server import mlx_vlm_server

    mlx_vlm_server.main(
        args=["--host", host, "--port", str(port)],
        prog_name="mineru-kit vlm-server",
        standalone_mode=False,
    )


if __name__ == "__main__":
    main()