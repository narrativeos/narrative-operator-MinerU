# Copyright (c) Opendatalab. All rights reserved.
"""MinerU 监控页的共享层：只读快照 + 文本渲染。

CLI（``mineru-kit monitor`` / ``./setup.sh monitor``）与 api-server 内置的 `/monitor` 页
都建立在同一份快照上：采集与判定只在这里实现一次。

- :func:`collect_snapshot` —— 只读采集，机器可读，带 ``schema_version``。
- :class:`SnapshotSources` —— 数据源注入点；服务端传入进程内的源。
- :func:`server_state` —— 把快照折算成 `/monitor/state` 的响应。
- :func:`render_view` —— 无颜色文本渲染。
- :func:`probe` / :data:`SERVICE_PORTS` —— 服务端口表与可达性判定，status 也走这里。
"""

from .render import DEFAULT_VIEW, DEFAULT_WIDTH, MODEL_STATUS_LABELS, human_duration, render_view
from .services import HEALTH_PATHS, SERVICE_PORTS, probe
from .snapshot import (
    MODEL_STATUS_LOADED,
    MODEL_STATUS_LOADING,
    MODEL_STATUS_UNLOADED,
    QUEUE_STATUSES,
    SCHEMA_VERSION,
    VIEWS,
    SnapshotCache,
    SnapshotSources,
    collect_gpu,
    collect_models,
    collect_queue,
    collect_services,
    collect_snapshot,
    local_sources,
    model_status,
    normalize_queue_counts,
    queue_db_path,
    server_state,
)

__all__ = [
    "DEFAULT_VIEW",
    "DEFAULT_WIDTH",
    "HEALTH_PATHS",
    "MODEL_STATUS_LABELS",
    "MODEL_STATUS_LOADED",
    "MODEL_STATUS_LOADING",
    "MODEL_STATUS_UNLOADED",
    "QUEUE_STATUSES",
    "SCHEMA_VERSION",
    "SERVICE_PORTS",
    "SnapshotCache",
    "SnapshotSources",
    "VIEWS",
    "collect_gpu",
    "collect_models",
    "collect_queue",
    "collect_services",
    "collect_snapshot",
    "human_duration",
    "local_sources",
    "model_status",
    "normalize_queue_counts",
    "probe",
    "queue_db_path",
    "render_view",
    "server_state",
]
