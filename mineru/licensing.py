# Copyright (c) Opendatalab. All rights reserved.
"""MinerU 许可与合规标识的唯一来源。

`LICENSE.md` 的附加条款第 1 条给出商业门槛，第 2 条要求基于 MinerU 提供的在线服务在
产品界面或公开文档的显著位置标明使用了 MinerU。本模块只提供纯常量与纯函数：不读取
环境变量、不导入第三方依赖、模块级无副作用，供 WebUI、HTTP API、监控页与文档在运行时
取用同一份文案，避免标识文字在各入口分叉。

商业门槛只用于向使用者说明，不在运行时做任何判定。
"""

from __future__ import annotations

import html

LICENSE_NAME = "MinerU Open Source License"
LICENSE_NAME_ZH = "MinerU 开源许可协议"
LICENSE_FILE = "LICENSE.md"
NOTICE_FILE = "NOTICE"
LICENSE_URL = "https://github.com/opendatalab/MinerU/blob/master/LICENSE.md"
NOTICE_URL = "https://github.com/opendatalab/MinerU/blob/master/NOTICE"
APACHE_2_0_URL = "https://www.apache.org/licenses/LICENSE-2.0"
PROJECT_URL = "https://mineru.net/"

# 上游与 fork 的归属地址：声明与署名文字从这里取值，避免各处写法分叉。
UPSTREAM_REPO_URL = "https://github.com/opendatalab/MinerU"
FORK_REPO_URL = "https://github.com/narrativeos/narrative-operator-MinerU"
UPSTREAM_HOLDER = "OpenDataLab"

# 附加条款第 1 条：满足任一条件需另行取得商业许可。
MAU_THRESHOLD = 100_000_000
MONTHLY_REVENUE_THRESHOLD_USD = 20_000_000
COMMERCIAL_THRESHOLDS_EN = (
    "Commercial use needs no separate license unless monthly active users exceed 100 million "
    "or total monthly revenue exceeds USD 20 million."
)
COMMERCIAL_THRESHOLDS_ZH = "商业用途无需另行取得商业许可，除非月活跃用户数超过 1 亿或月总收入超过 2000 万美元。"

# 附加条款第 2 条：在线服务标识文案。
ATTRIBUTION_EN = "Document extraction powered by MinerU"
ATTRIBUTION_ZH = "文档解析能力由 MinerU 提供"
LICENSE_LABEL_EN = "License"
LICENSE_LABEL_ZH = "许可协议"

# FastAPI 公开文档首页（/docs）的标识段落，同时满足中英文读者的标识义务。
OPENAPI_DESCRIPTION = (
    f"**{ATTRIBUTION_ZH}** · *{ATTRIBUTION_EN}*\n\n"
    f"本服务基于 MinerU 构建，遵循 [{LICENSE_NAME_ZH}]({LICENSE_URL})（Apache License 2.0 附加条款）；"
    f"{COMMERCIAL_THRESHOLDS_ZH}\n\n"
    f"This service is built on MinerU and is licensed under the "
    f"[{LICENSE_NAME}]({LICENSE_URL}) (Apache License 2.0 with additional conditions); "
    f"{COMMERCIAL_THRESHOLDS_EN}"
)


def attribution_text(*, english: str = ATTRIBUTION_EN, chinese: str = ATTRIBUTION_ZH) -> str:
    """纯文本场景（页脚、日志、CLI）使用的双语标识。"""
    return f"{chinese} · {english}"


def attribution_html(
    *,
    text: str | None = None,
    license_label: str = LICENSE_LABEL_EN,
    css_class: str = "mineru-attribution",
) -> str:
    """带许可协议链接的标识 HTML，供静态页面（监控页等）直接使用。

    Args:
        text: 可见文案；默认双语。传入单一语言文案即可避免重复。
        license_label: 许可协议链接文字。
        css_class: 容器类名，界面侧可复用自有样式。
    """
    visible = html.escape(attribution_text() if text is None else text, quote=True)
    label = html.escape(license_label, quote=True)
    return (
        f'<span class="{css_class}">{visible}'
        " &middot; "
        f'<a class="{css_class}-link" href="{LICENSE_URL}" target="_blank" rel="license noopener">{label}</a>'
        f"</span>"
    )


def license_info() -> dict[str, str]:
    """FastAPI `license_info` 字段，使 OpenAPI 文档声明许可来源。"""
    return {"name": LICENSE_NAME, "url": LICENSE_URL}


__all__ = [
    "APACHE_2_0_URL",
    "ATTRIBUTION_EN",
    "ATTRIBUTION_ZH",
    "COMMERCIAL_THRESHOLDS_EN",
    "COMMERCIAL_THRESHOLDS_ZH",
    "FORK_REPO_URL",
    "LICENSE_FILE",
    "LICENSE_NAME",
    "LICENSE_NAME_ZH",
    "LICENSE_URL",
    "MAU_THRESHOLD",
    "MONTHLY_REVENUE_THRESHOLD_USD",
    "NOTICE_FILE",
    "NOTICE_URL",
    "OPENAPI_DESCRIPTION",
    "PROJECT_URL",
    "UPSTREAM_HOLDER",
    "UPSTREAM_REPO_URL",
    "attribution_html",
    "attribution_text",
    "license_info",
]
