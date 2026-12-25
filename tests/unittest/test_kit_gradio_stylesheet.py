"""WebUI 的选择器必须有生产者。

起因：WebUI 的队列界面桥接是这么活下来的——`.mineru-queue-*` 的 16 个类名在 Python 侧零生产者，
JS 的点击分支永不命中，而它顶掉了上游那条 `.mineru-convert-button` 分支。那套「Redis 队列服务 +
外部 FastAPI + Docker Compose」架构（`23f6f390`／`b513fd29`）早已不在树里。样式表与前端脚本里
查询的类名都按同一标准看住：要么有渲染方，要么进挂账名单，不允许无声增长。
"""

from __future__ import annotations

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RESOURCES = REPO_ROOT / "webui" / "mineru_webui" / "resources"
CSS_PATH = RESOURCES / "gradio_app.css"
APP_JS = RESOURCES / "gradio_app.js"
SELECTOR = re.compile(r"\.(mineru-[a-z0-9-]+)")

# 已知无生产者的选择器。名单为空：原先挂账的 4 条（`mineru-shell`、`mineru-workspace-row`、
# `mineru-result-tabs`、`mineru-result-file`）已删除。核对方式是全仓取证而不是「看一眼界面」：
# 类名只出现在样式表、本测试和 ADR-0044 里，`mineru/**` 的 Python（含 `elem_classes=`）、JS、HTML
# 与 desktop 侧零命中——没有任何代码路径能把这些类名放进 DOM，样式规则因此永远匹配不到元素。
# 这比在浏览器里看某一次渲染更强：浏览器只能证明那一次没出现，取证证明任何路径都发不出它。
# 名单只允许缩短，不允许增长——见 test_suspected_dead_selectors_are_still_present。
SUSPECTED_DEAD: frozenset[str] = frozenset()

# 已退役的队列服务界面。架构已删除，不得被任何入口引回。
# 只匹配类名形态：`data-mineru-queue-key` 是 status.py 里活的属性名，不是这套界面的一部分。
RETIRED_USAGE = re.compile(r"(?<!data-)mineru-(?:queue-|hidden-input)")


def _css_selectors() -> set[str]:
    """样式表里出现过的 `.mineru-*` 类名。"""
    return set(SELECTOR.findall(CSS_PATH.read_text(encoding="utf-8")))


def _producers(exclude: Path) -> str:
    """可能给出这些元素的一切来源：Python 渲染、JS 生成、HTML 模板与其它样式表，不含被检查的文件自身。"""
    # 4.5 把 WebUI 迁到独立包 mineru_webui（webui/mineru_webui/），渲染方取证范围随之扩到两棵树。
    chunks = [
        path.read_text(encoding="utf-8", errors="ignore")
        for pattern in ("mineru/**/*.py", "webui/**/*.py")
        for path in REPO_ROOT.glob(pattern)
    ]
    for path in RESOURCES.iterdir():
        if path.is_file() and path != exclude and path.suffix in {".py", ".js", ".html", ".css"}:
            chunks.append(path.read_text(encoding="utf-8", errors="ignore"))
    return "\n".join(chunks)


def test_css_selectors_have_producer() -> None:
    """每条 `.mineru-*` 样式都得对应到真会渲染出来的元素，否则就是死样式。"""
    producers = _producers(exclude=CSS_PATH)
    dead = sorted(name for name in _css_selectors() if name not in producers)
    assert set(dead) <= SUSPECTED_DEAD, f"新增无生产者的选择器：{dead}"


def test_suspected_dead_selectors_are_still_present() -> None:
    """挂账名单不能变成永久通行证：选择器一旦删掉，名单要同步缩短。"""
    stale = sorted(SUSPECTED_DEAD - _css_selectors())
    assert not stale, f"这些选择器已不在样式表里，请从 SUSPECTED_DEAD 移除：{stale}"


def _js_selectors() -> set[str]:
    """前端脚本里查询的 `.mineru-*` 类名。"""
    js = APP_JS.read_text(encoding="utf-8")
    return set(re.findall(r"\.(mineru-[a-z0-9-]+)", js))


def test_js_selectors_have_producer() -> None:
    """脚本里查询的类名也得真被渲染出来——队列桥接就是靠一条永不命中的分支活下来的。"""
    producers = _producers(exclude=APP_JS)
    dead = sorted(name for name in _js_selectors() if name not in producers)
    assert not dead, f"前端脚本查询了不会被渲染的类名：{dead}"


def test_retired_queue_bridge_stays_out() -> None:
    """退役的队列桥接不得重新出现在样式、前端脚本或界面装配里。"""
    sources = [CSS_PATH, APP_JS, *sorted((REPO_ROOT / "mineru" / "kit" / "gradio").glob("*.py"))]
    for path in sources:
        text = path.read_text(encoding="utf-8")
        found = sorted({match.group(0) for match in RETIRED_USAGE.finditer(text)})
        assert not found, f"{path.name} 又引用了已退役的队列界面选择器：{found}"
