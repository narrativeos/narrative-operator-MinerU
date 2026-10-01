"""mineru translate — translate a parsed document into a target language."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import typer

from ...config import config as global_config
from ...errors import MineruError
from ...parser import parse
from ...parser.base import ParseResult
from ...parser.page_range import normalize_page_range_input
from ...render import PdfLayout, render_pdf
from ...translate import TranslationCache, translate_middle_json
from ...types import Tier
from ...utils.i18n import t
from ..contracts import CliContext
from ..path_utils import normalize_cli_path
from ..runtime import run_cli


@dataclass(frozen=True)
class TranslateOutput:
    """翻译产物摘要，供文本与 JSON 两种输出模式复用。"""

    output_dir: str
    files: tuple[str, ...]
    total_units: int
    translated: int
    cache_hits: int
    failed: int
    fallbacks: int
    elapsed_seconds: float


def translate_cmd(
    path: str = typer.Argument(..., help=t("Document file or a middle_json.json to translate")),
    lang_out: str = typer.Option(None, "--lang-out", help=t("Target language (default: config translate.lang_out)")),
    lang_in: str = typer.Option(None, "--lang-in", help=t("Source language hint; 'auto' detects (default: auto)")),
    tier: Tier | None = typer.Option(None, "--tier", help=t("Parse tier for document input: flash, basic, standard, advanced")),
    pages: str = typer.Option(None, "-p", "--pages", help=t("PDF pages for document input: '1-5,8,r3-r1' or 'all'")),
    output: str = typer.Option(None, "-o", "--output", help=t("Output directory (default: <name>.translated/ next to input)")),
    no_pdf: bool = typer.Option(False, "--no-pdf", help=t("Skip the translated PDF output")),
    json_mode: bool = typer.Option(False, "--json", help=t("JSON output")),
) -> None:
    """Translate a document or middle_json.json into a target language."""
    ctx = CliContext(json_mode=json_mode)
    run_cli(
        ctx,
        lambda: _translate(
            path,
            lang_out=lang_out,
            lang_in=lang_in,
            tier=tier,
            pages=pages,
            output=output,
            no_pdf=no_pdf,
            json_mode=json_mode,
        ),
        render=_render_translate,
    )


def _validate_page_range_input(page_range: str | None) -> None:
    """复用共享语法校验，并把错误参数定位到 CLI 的 pages 选项。"""
    try:
        normalize_page_range_input(page_range)
    except MineruError as exc:
        raise MineruError(exc.code, str(exc), "pages") from None


def _load_parse_result(file_path: Path, *, tier: Tier | None, pages: str | None) -> ParseResult:
    """middle_json.json 直接读取；其他文件走完整解析。"""
    if file_path.suffix.lower() == ".json":
        try:
            with open(file_path, encoding="utf-8") as stream:
                return ParseResult.from_dict(json.load(stream))
        except (OSError, ValueError) as exc:
            raise MineruError("invalid_middle_json", t("Failed to read middle JSON: {error}", error=exc), "path") from None
    _validate_page_range_input(pages)
    return parse(file_path, tier=tier or "standard", page_range=normalize_page_range_input(pages) or "")


def _default_output_dir(file_path: Path) -> Path:
    return file_path.with_name(f"{file_path.stem}.translated")


def _write_artifacts(
    result: ParseResult,
    out_dir: Path,
    *,
    source_dir: Path | None,
    no_pdf: bool,
) -> tuple[str, ...]:
    """写出翻译产物，返回写出的文件名列表。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    def write_text(name: str, content: str) -> None:
        (out_dir / name).write_text(content, encoding="utf-8")
        written.append(name)

    write_text("markdown.md", result.markdown())
    write_text("middle_json.json", result.to_json())
    write_text("structured_content.json", json.dumps(result.structured_content(), ensure_ascii=False, indent=2))

    if not no_pdf and result.middle_json.metadata.file_suffix == "pdf":
        asset_resolver = None
        if source_dir is not None:

            def asset_resolver(ref: str) -> bytes:
                return (source_dir / ref).read_bytes()

        pdf_bytes = render_pdf(result.middle_json, asset_resolver=asset_resolver, layout=PdfLayout.AUTO)
        (out_dir / "translated.pdf").write_bytes(pdf_bytes)
        written.append("translated.pdf")
    return tuple(written)


def _translate(
    path: str,
    *,
    lang_out: str | None,
    lang_in: str | None,
    tier: Tier | None,
    pages: str | None,
    output: str | None,
    no_pdf: bool,
    json_mode: bool,
) -> TranslateOutput:
    file_path = Path(normalize_cli_path(path))
    if not file_path.exists():
        raise MineruError("file_not_found", t("File not found: {path}", path=file_path), "path")

    parse_result = _load_parse_result(file_path, tier=tier, pages=pages)

    updates: dict[str, Any] = {}
    if lang_out is not None:
        updates["lang_out"] = lang_out
    if lang_in is not None:
        updates["lang_in"] = lang_in
    translate_config = global_config.translate.model_copy(update=updates)

    progress_callback = None
    if not json_mode:

        def progress_callback(done: int, total: int) -> None:
            if total > 0 and (done % max(1, total // 10) == 0 or done == total):
                print(t("  Translating {done}/{total} units...", done=done, total=total), flush=True)

    cache = TranslationCache(translate_config.resolved_cache_path)
    translation = translate_middle_json(
        parse_result.middle_json,
        translate_config,
        cache=cache,
        progress_callback=progress_callback,
    )

    out_dir = Path(normalize_cli_path(output)) if output else _default_output_dir(file_path)
    source_dir = file_path.parent if file_path.suffix.lower() == ".json" else None
    files = _write_artifacts(
        ParseResult(middle_json=translation.middle_json),
        out_dir,
        source_dir=source_dir,
        no_pdf=no_pdf,
    )
    stats = translation.stats
    return TranslateOutput(
        output_dir=str(out_dir),
        files=files,
        total_units=stats.total_units,
        translated=stats.translated,
        cache_hits=stats.cache_hits,
        failed=stats.failed,
        fallbacks=stats.fallbacks,
        elapsed_seconds=round(stats.elapsed_seconds, 2),
    )


def _render_translate(output: TranslateOutput) -> str:
    lines = [
        t(
            "Translated {translated}/{total} units ({hits} cache hits, {failed} failed, {fallbacks} fallbacks) in {seconds}s.",
            translated=output.translated,
            total=output.total_units,
            hits=output.cache_hits,
            failed=output.failed,
            fallbacks=output.fallbacks,
            seconds=output.elapsed_seconds,
        ),
        t("Written to {path}:", path=output.output_dir),
    ]
    lines.extend(f"  - {name}" for name in output.files)
    return "\n".join(lines)


__all__ = ["translate_cmd"]
