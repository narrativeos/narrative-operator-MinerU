"""许可附加条款的仓库侧合规检查：条款完整、标识存在于各在线服务入口。"""

from __future__ import annotations

from pathlib import Path

from mineru import licensing

REPO_ROOT = Path(__file__).resolve().parents[2]

# 承载在线服务能力的入口：界面或公开文档必须出现 MinerU 标识。
SERVICE_SOURCES = (
    "mineru/parser/api_server.py",
    "mineru/kit/router/app.py",
    "mineru/kit/file_parse/app.py",
    "mineru/doclib/server.py",
)


def _read(relative: str) -> str:
    return (REPO_ROOT / relative).read_text(encoding="utf-8")


def test_license_carries_all_four_additional_terms() -> None:
    """中英文两版条款必须同时在场，且门槛数字一致，避免版本分叉。"""
    license_text = _read("LICENSE.md")
    for marker in (
        "Apache License 2.0",
        "Commercial License and Thresholds",
        "Online Service Attribution Obligation",
        "Termination",
        "Definitions",
        "商业许可与门槛",
        "在线服务标识义务",
        "协议终止",
        "定义",
    ):
        assert marker in license_text, marker
    for marker in ("100 million", "USD 20 million", "1 亿", "2000 万美元"):
        assert marker in license_text, marker


def test_notice_ships_with_the_distribution() -> None:
    """Apache 第 4 条要求的声明文件存在，并随发行包一起分发。"""
    notice = _read("NOTICE")
    assert "MinerU" in notice
    assert "Apache License 2.0" in notice
    assert 'license-files = ["LICENSE.md", "NOTICE"]' in _read("pyproject.toml")


def test_attribution_constants_match_license_terms() -> None:
    """标识文案的唯一来源必须与条款一致，且自带许可链接。"""
    assert licensing.MAU_THRESHOLD == 100_000_000
    assert licensing.MONTHLY_REVENUE_THRESHOLD_USD == 20_000_000
    assert "MinerU" in licensing.ATTRIBUTION_EN
    assert "MinerU" in licensing.ATTRIBUTION_ZH
    rendered = licensing.attribution_html()
    assert "MinerU" in rendered
    assert licensing.LICENSE_URL in rendered
    assert licensing.LICENSE_NAME in licensing.OPENAPI_DESCRIPTION


def test_online_service_entry_points_carry_attribution() -> None:
    """WebUI 页脚、监控页与每个 FastAPI 服务的公开文档都必须带标识。"""
    app_source = _read("mineru/kit/gradio/app.py")
    assert "_render_attribution()" in app_source
    monitor = _read("mineru/parser/monitor_page.py")
    assert licensing.ATTRIBUTION_EN in monitor
    assert licensing.LICENSE_URL in monitor
    for relative in SERVICE_SOURCES:
        source = _read(relative)
        assert "description=OPENAPI_DESCRIPTION" in source, relative
        assert "license_info=license_info()" in source, relative


def test_gradio_attribution_labels_are_bilingual() -> None:
    """页脚标识走既有双语词典，两个语言都指向 MinerU。"""
    from mineru.kit.gradio.i18n import MESSAGES

    for key in ("attribution_powered", "attribution_license"):
        english, chinese = MESSAGES[key]
        assert english and chinese, key
    assert "MinerU" in MESSAGES["attribution_powered"][0]
    assert "MinerU" in MESSAGES["attribution_powered"][1]


def test_docs_publish_the_license_page_in_both_languages() -> None:
    """公开文档必须能查到条款解读，并进入站点导航。"""
    assert "100 million" in _read("docs/en/reference/license.md")
    assert "1 亿" in _read("docs/zh/reference/license.md")
    for relative in ("docs/en/reference/license.md", "docs/zh/reference/license.md"):
        assert licensing.LICENSE_URL in _read(relative), relative
    assert "reference/license.md" in _read("mkdocs.yml")


def test_fork_notice_credits_upstream_in_both_languages() -> None:
    """fork 声明必须同时承认上游权益并说明自身增量，两个语言版本都要在。"""
    for relative in ("README.md", "README_zh-CN.md"):
        notice = _read(relative)
        assert licensing.UPSTREAM_REPO_URL in notice, relative
        assert licensing.UPSTREAM_HOLDER in notice, relative
        assert licensing.LICENSE_URL in notice, relative
        # 自身价值：增量清单与「缺陷由 fork 负责」的归属声明。
        assert "mineru/queue" in notice and "mineru/translate" in notice, relative
        assert "upstream-behavior-review.md" in notice, relative
    notice_file = _read("NOTICE")
    assert "Fork and upstream rights" in notice_file
    assert licensing.FORK_REPO_URL in notice_file
    assert "not affiliated with, endorsed" in notice_file


__all__ = ["SERVICE_SOURCES"]
