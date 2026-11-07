"""服务地址规范化与 Router 能力匹配（ADR-0041 P2/P3）。

`--upstream-url` / `--remote-url` 都需要**源地址**，但用户最容易粘成 ``.../v1``，
拼出来就是 ``/v1/v1/health``。这里把两类错误一次性钉住：URL 归一，以及 Router 的
Tasks 侧能力声明（fork 用 ``task_sources``，上游只有 ``sources``）。不加载模型。
"""

from __future__ import annotations

import pytest

from mineru.kit.router.workers import RouterSettings, WorkerPool, normalize_base_url
from mineru.parser.api_client import MinerUApiParser
from mineru.utils.service_url import normalize_service_url


def test_service_url_accepts_the_v1_form_users_paste() -> None:
    for value in ("http://127.0.0.1:8401", "http://127.0.0.1:8401/", "http://127.0.0.1:8401/v1", "http://127.0.0.1:8401/v1/"):
        assert normalize_service_url(value) == "http://127.0.0.1:8401"


def test_service_url_keeps_mount_prefixes() -> None:
    assert normalize_service_url("https://host/mineru") == "https://host/mineru"
    assert normalize_service_url("https://host/mineru/v1") == "https://host/mineru"
    # 只有最后一段恰好是 v1 才去掉；更深的路径是调用方的真实前缀。
    assert normalize_service_url("http://host/v1/api") == "http://host/v1/api"


@pytest.mark.parametrize(
    "bad",
    ["http://u:p@host/", "http://@host/", "http://host/x?a=1", "http://host/x#f", "http://host?", "http://host#", "ftp://host/", "  "],
)
def test_service_url_rejects_unusable_forms(bad: str) -> None:
    with pytest.raises(ValueError):
        normalize_service_url(bad)


def test_client_base_url_is_the_origin() -> None:
    """客户端自己拼 /v1/tasks，因此传入的 .../v1 必须被归一。"""
    assert MinerUApiParser(api_url="http://127.0.0.1:8401/v1")._base_url == "http://127.0.0.1:8401"


def test_router_base_url_normalization_matches_client() -> None:
    assert normalize_base_url("http://127.0.0.1:8401/v1") == normalize_service_url("http://127.0.0.1:8401/v1")


def _pool_with_features(features: dict[str, object]) -> WorkerPool:
    pool = WorkerPool(RouterSettings(local_gpus="none"))
    worker, _ = pool.register_remote("http://127.0.0.1:8401")
    worker.state = "active"
    worker.healthy = True
    worker.features = features
    return pool


def test_capable_workers_reads_task_sources_then_sources() -> None:
    """上游只声明 sources（Tasks 词表）；fork 额外声明 task_sources。两种都要能匹配。"""
    upstream_only = _pool_with_features({"sources": ["upload", "url"], "task_output_formats": ["default"]})
    assert upstream_only.capable_workers(tier=None, required_sources={"upload"}, required_task_outputs={"default"})

    fork_style = _pool_with_features(
        {"sources": ["file_id", "inline", "url"], "task_sources": ["upload", "url"], "task_output_formats": ["default"]}
    )
    assert fork_style.capable_workers(tier=None, required_sources={"upload"}, required_task_outputs={"default"})

    # 没有 upload 通道的服务不能被视为可接 Tasks 上传。
    no_upload = _pool_with_features({"sources": ["url"], "task_output_formats": ["default"]})
    assert not no_upload.capable_workers(tier=None, required_sources={"upload"}, required_task_outputs={"default"})
