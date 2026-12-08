# Copyright (c) Opendatalab. All rights reserved.
"""共享 PDF 图像服务，并保留 MinerU 的渲染资源配置。"""

from __future__ import annotations
import inspect
import os
from typing import TYPE_CHECKING, Any, Literal
import docvortex.document.pdf.raster as _raster
from docvortex.document.pdf import images as _images
from docvortex.document.pdf.images import DEFAULT_PDF_IMAGE_DPI
from docvortex.document.pdf.images import (
    ImageType,
    pdf_page_to_image,
    shutdown_pdf_render_executor,
    load_images_from_pdf_core,
    crop_img,
    get_crop_img,
    get_crop_np_img,
)
from loguru import logger


if TYPE_CHECKING:
    from docvortex.document.pdf import PDFDocument, PDFRenderSession


def _positive_int_env(name: str, default: int) -> int:
    """保留现有正整数配置校验与缺省值。"""
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _bool_env(name: str, default: bool) -> bool:
    """识别宿主布尔配置，未设置或非法时继承引擎配置。"""
    value = os.environ.get(name, "").strip().lower()
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    return default


def get_load_images_dpi() -> int:
    """读取宿主页图 DPI，兼容尚未提供配置读取接口的引擎。"""
    getter = getattr(_raster, "get_default_pdf_render_dpi", None)
    return _positive_int_env("MINERU_PDF_RENDER_DPI", getter() if getter else DEFAULT_PDF_IMAGE_DPI)


def get_load_images_auto_upscale() -> bool:
    """读取宿主小页放大开关，缺省时沿用引擎设置。"""
    getter = getattr(_raster, "get_pdf_auto_upscale", None)
    return _bool_env("MINERU_PDF_AUTO_UPSCALE", getter() if getter else True)


def get_load_images_max_upscale_dpi() -> int:
    """读取宿主小页放大上限，缺省时沿用引擎设置。"""
    getter = getattr(_raster, "get_pdf_max_upscale_dpi", None)
    return _positive_int_env("MINERU_PDF_MAX_UPSCALE_DPI", getter() if getter else 320)


def get_load_images_timeout() -> int:
    """读取宿主 PDF 页面渲染超时。"""
    return _positive_int_env("MINERU_PDF_RENDER_TIMEOUT", 300)


def get_load_images_threads() -> int:
    """读取宿主 PDF 页面渲染并发限制。"""
    return _positive_int_env("MINERU_PDF_RENDER_THREADS", 3)


# 以下量只用于把渲染结果换算成“整页拍平去 OCR 检测时看不看得到正文”，不参与渲染：
# 正文参考字号取常见中文正文档位；960 是 det 的 limit_side_len（limit_type="max"，见
# mineru/model/ocr/pp_ocr_v6_onnx.py）。注意字高 = 字号 * min(scale, 960 / 页面长边pt)：
# scale 在 det 这一步被约掉，所以页图的 dpi 高低不改变结论，真正的量是页面在点空间里的尺
# 度。实测：1772x3347pt 页上 10.5pt 正文不论渲染 75dpi 还是 200dpi，进 det 都只剩约 3px，
# 两个框都只能找到标题；而解析整页为单个图块时走逐块裁切，不拍平，因此不受此限制。
_REFERENCE_BODY_FONT_PT = 10.5
_DET_LONG_SIDE_LIMIT_PX = 960
_MIN_DET_BODY_HEIGHT_PX = 8.0


def estimate_det_body_height_px(scale: float, pixel_size: tuple[int, int]) -> float | None:
    """把渲染缩放与页图像素尺寸换算为“整页拍平去检测”时的正文字高（像素）。

    无法估算时返回 ``None``，调用方不得据此作出结论。
    """
    long_side_px = max(int(pixel_size[0]), int(pixel_size[1]))
    if scale <= 0 or long_side_px <= 0:
        return None
    det_ratio = min(1.0, _DET_LONG_SIDE_LIMIT_PX / long_side_px)
    return _REFERENCE_BODY_FONT_PT * scale * det_ratio


def log_page_geometry_resolution_bound(
    images: list[dict[str, Any]] | None,
    *,
    start_page_id: int = 0,
    dpi: int = DEFAULT_PDF_IMAGE_DPI,
) -> None:
    """对“整页拍平后字高不够”的大幅面页面记一条事实，不当结论。

    只读 ``img_pil`` 尺寸与 ``scale``，不重新渲染也不持有图像。base64 载荷没有像素尺寸，直接跳过。
    这里不声明正文一定丢：只有整页拍平送检时才受此限制，逐块裁切识别的页面不受影响。
    形态不是预期列表（替身返回值、空结果）时不做几何记录。
    """
    pages = images if isinstance(images, list) else []
    for offset, image in enumerate(pages):
        size = getattr(image.get("img_pil"), "size", None)
        scale = float(image.get("scale", 0) or 0)
        if size is None or scale <= 0:
            continue
        height_px = estimate_det_body_height_px(scale, size)
        if height_px is None or height_px >= _MIN_DET_BODY_HEIGHT_PX:
            continue
        long_side_pt = max(size[0], size[1]) / scale
        bound = "det 的长边预算" if _DET_LONG_SIDE_LIMIT_PX < max(size[0], size[1]) else "渲染分辨率"
        capped = 72 * scale < dpi - 1e-6
        render_note = f"，渲染被上限压到 {72 * scale:.0f}dpi（请求 {dpi}dpi）" if capped else ""
        logger.info(
            f"大幅面页面几何: page_idx={start_page_id + offset}, 页面长边约 {long_side_pt:.0f}pt, "
            f"渲染 {size[0]}x{size[1]}px{render_note}, 受{bound}约束（{_DET_LONG_SIDE_LIMIT_PX}px）; "
            f"整页拍平送检时 {_REFERENCE_BODY_FONT_PT}pt 正文只剩约 {height_px:.1f}px。"
            f"仅当该页被整页拍平送检时才会影响识别；按块裁切识别不受此影响。"
        )


def get_document_render_session(document: PDFDocument) -> PDFRenderSession | None:
    """按共享后端选择复用文档会话，选中新接口但引擎缺失时明确报错。"""
    selector = getattr(_images, "get_pdf_render_backend", None)
    if selector is None:
        if os.environ.get("DOCVORTEX_PDF_RENDER_BACKEND", "legacy").strip().lower() != "legacy":
            raise RuntimeError("Installed DocVortex does not support PDF render sessions")
        return None
    if selector() != "session":
        return None
    factory = getattr(document, "get_render_session", None)
    if not callable(factory):
        raise RuntimeError("PDF document does not support get_render_session; upgrade DocVortex")
    return factory(threads=get_load_images_threads(), timeout=get_load_images_timeout())


def load_images_from_pdf_bytes_range(
    pdf_bytes: bytes,
    dpi: int | None = None,
    start_page_id: int = 0,
    end_page_id: int = 0,
    image_type: Literal["pil_img", "base64_img"] = "pil_img",
    timeout: int | None = None,
    threads: int | None = None,
    *,
    auto_upscale: bool | None = None,
    max_upscale_dpi: int | None = None,
    document: PDFDocument | None = None,
    session: PDFRenderSession | None = None,
) -> list[dict[str, Any]]:
    """向独立引擎传入宿主配置，按后端复用同一文档的渲染会话。"""
    if getattr(_images, "get_pdf_render_backend", None) is None:
        if session is not None or os.environ.get("DOCVORTEX_PDF_RENDER_BACKEND", "legacy").strip().lower() != "legacy":
            raise RuntimeError("Installed DocVortex does not support PDF render sessions")
    if session is None and document is not None:
        session = get_document_render_session(document)
    load = _images.load_images_from_pdf_bytes_range
    parameters = inspect.signature(load).parameters
    accepts_kwargs = any(param.kind == inspect.Parameter.VAR_KEYWORD for param in parameters.values())
    adaptive_options = {
        "auto_upscale": get_load_images_auto_upscale() if auto_upscale is None else auto_upscale,
        "max_upscale_dpi": get_load_images_max_upscale_dpi() if max_upscale_dpi is None else max_upscale_dpi,
    }
    supported_options = {
        key: value
        for key, value in adaptive_options.items()
        if accepts_kwargs
        or (
            key in parameters
            and parameters[key].kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
        )
    }
    resolved_dpi = get_load_images_dpi() if dpi is None else dpi
    images = load(
        pdf_bytes,
        dpi=resolved_dpi,
        start_page_id=start_page_id,
        end_page_id=end_page_id,
        image_type=image_type,
        timeout=get_load_images_timeout() if timeout is None else timeout,
        threads=get_load_images_threads() if threads is None else threads,
        **supported_options,
        **({"session": session} if session is not None else {}),
    )
    log_page_geometry_resolution_bound(images, start_page_id=start_page_id, dpi=resolved_dpi)
    return images


__all__ = [
    "ImageType",
    "estimate_det_body_height_px",
    "get_document_render_session",
    "get_load_images_dpi",
    "get_load_images_auto_upscale",
    "get_load_images_max_upscale_dpi",
    "get_load_images_timeout",
    "get_load_images_threads",
    "log_page_geometry_resolution_bound",
    "pdf_page_to_image",
    "shutdown_pdf_render_executor",
    "load_images_from_pdf_bytes_range",
    "load_images_from_pdf_core",
    "crop_img",
    "get_crop_img",
    "get_crop_np_img",
]
