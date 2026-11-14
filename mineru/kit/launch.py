"""MinerU 本地服务启动器 — 根目录 `setup.sh` / `setup.ps1` 的唯一实现。

设计约束（见 CLAUDE.md「确定性优先」）:

- 模块级只导入标准库。`status` 在依赖尚未安装时也必须可用，服务本身通过子进程调用
  `mineru.kit.main`，本进程不加载 torch / vllm 等重依赖。
- 模式与服务的对应关系是静态映射（``MODE_SERVICES``），不做运行时注册。
- 端口、显存、GPU 索引等全部来自显式命令行选项或 ``MINERU_*`` 环境变量，不读取隐式配置。

用法:

    .venv/bin/python -m mineru.kit.launch [mode] [options]

模式:

    api      VLM 服务 + V1 解析 API（默认）
    webui    Gradio Web UI（自带托管 V1 API server）
    vlm      仅 OpenAI 兼容 VLM 服务
    router   Router 服务（多卡编排）
    all      VLM 服务 + Web UI
    status   探测各服务端口与健康检查，不启动任何进程
    install  仅打印环境与版本
    stop     停掉本 checkout 的服务（也对应根目录 stop.sh）
    modes    列出在跑的服务对应的 mode（只读，供 update.sh 选重启目标）
    restart  先停后启，目标 mode 按在跑的服务反推（也对应根目录 update.sh）
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

# 服务端口表。定义在 mineru.monitor.services（监控页与 status 共用），但 launch.py 需要能在
# 依赖尚未安装时按文件路径直接执行，因此这里保留一份 stdlib-only 的同形表；
# test_monitor_snapshot 断言两边逐键相等，禁止漂移。与退役前的
# scripts/start_mineru_local.sh 保持一致，避免已有文档/收藏失效。
DEFAULT_PORTS: dict[str, int] = {"webui": 8400, "api": 8401, "vlm": 8402, "router": 8403}

# 端口环境变量名；沿用 LOCAL_START.md 中已有的名称。
PORT_ENV_NAMES: dict[str, str] = {
    "webui": "MINERU_GRADIO_PORT",
    "api": "MINERU_API_PORT",
    "vlm": "MINERU_OPENAI_PORT",
    "router": "MINERU_ROUTER_PORT",
}

# 健康检查路径；与 mineru.monitor.services.HEALTH_PATHS 同源，由测试钉住（见 DEFAULT_PORTS 说明）。
# webui 走 Gradio 首页。
HEALTH_PATHS: dict[str, str] = {"api": "/v1/health", "router": "/v1/health", "vlm": "/v1/models", "webui": "/"}

# 默认只固定第一张卡；与 mineru.model.runtime.device.DEFAULT_CUDA_VISIBLE_DEVICE 一致，
# 由 test_service_default_gpu 钉住。
DEFAULT_GPU: Final = "0"

# 模式 → 需要拉起的服务，顺序即启动顺序。静态映射，不注册、不反射。
MODE_SERVICES: dict[str, tuple[str, ...]] = {
    "api": ("vlm", "api"),
    "webui": ("webui",),
    "vlm": ("vlm",),
    "router": ("router",),
    "all": ("vlm", "webui"),
}

# --port / --extra 面向的服务（= 用户直接访问的那个），与启动顺序无关。
MODE_PORT_TARGET: dict[str, str] = {"api": "api", "webui": "webui", "vlm": "vlm", "router": "router", "all": "webui"}

MODE_HELP: dict[str, str] = {
    "api": "VLM 服务 + mineru-kit api-server（Standard/Advanced 走本地 VLM 服务）",
    "webui": "mineru-kit webui（自动托管一个 V1 API server）",
    "vlm": "mineru-kit vlm-server（OpenAI 兼容端点）",
    "router": "mineru-kit router（V1 API 多 worker 编排）",
    "all": "VLM 服务 + webui（webui 托管自己的 V1 API server）",
    "status": "探测服务端口与 /v1/health，不启动进程",
    "monitor": "只读监控页（服务 / 模型状态 / GPU / 任务队列），参数透给 mineru-kit monitor",
    "install": "确认环境与依赖，打印版本后退出",
    "stop": "停掉**本 checkout** 拉起的服务进程，不碰别的 checkout；不需要 .venv",
    "modes": "列出本 checkout 在跑的服务对应的 mode（无输出 = 没在跑；退出码 1/2），供 update.sh 用",
    "restart": "停掉本 checkout 的服务后按在跑的 mode 重新启动（更新代码或依赖后用）",
}

# 服务进程的命令行特征：launcher 固定用 `-m mineru.kit.main <service>` 拉起子进程，
# 而解释器路径就在本 checkout 的 .venv 里，两个条件合起来足以把同一台机器上
# 另一个 checkout 的服务区分开——停止不能靠端口猜，也不能按进程名扫全部。
KIT_PROCESS_MARKER: Final = "mineru.kit.main"
# mineru-kit 子命令 → 它能代表的 mode（静态映射）：更新入口重启前要知道「现在在跑什么」，
# 而子命令名与 mode 不是一对一（webui 自带 API server），不能拿进程名当 mode。
KIT_SUBCOMMAND_MODE: dict[str, str] = {"api-server": "api", "vlm-server": "vlm", "webui": "webui", "router": "router"}
# 先 TERM 后 KILL 之间的等待；vLLM 这类子进程需要时间自己退出。
STOP_GRACE_SECONDS: Final = 15.0

# 不拉起服务的 mode：只读或纯环境操作，与 MODE_SERVICES / MODE_PORT_TARGET 无关。
# restart 不在这里：它是「先停后启」的包装，停止之后仍会走正常启动路径。
NON_LAUNCH_MODES: frozenset[str] = frozenset({"status", "install", "monitor", "stop", "modes"})

# 先停后启的入口。mode 本身是位置参数，因此「重启指定服务」= 先看 modes/status 再跑
# restart，不需要 restart-<mode> 这种第二套命名。
RESTART_MODE: Final = "restart"

# VLM 推理引擎取值。inline 是 fork 特有取值：不拉独立 VLM 服务，由 api-server/webui
# 内联运行 llama.cpp（Windows / 无 NVIDIA 环境，参见 ADR-0038 与 docs/zh/usage/windows_setup.md）。
VLM_ENGINES: tuple[str, ...] = ("auto", "vllm", "lmdeploy", "mlx", "inline")

DEFAULT_MODE = "api"

# restart 已在 MODE_HELP 里（choices / 帮助表都只看那张表），因此不需要额外名单。
ALL_MODES: frozenset[str] = frozenset(MODE_HELP)

# 这类模式不拉起服务，参数也不属于启动器自己，因此原样透给 mineru-kit 子命令。
PASS_THROUGH_MODES: tuple[str, ...] = ("monitor",)
PORT_SCAN_SPAN_DEFAULT = 98
POLL_INTERVAL_SECONDS = 0.5
# 端口可用性探测里 connect 的等待上限。被拒绝的连接立刻返回，只有被防火墙静默丢弃时
# 才会等满，所以这个值只影响「扫过一串被过滤的端口」这种病态场景的耗时。
_PORT_CONNECT_TIMEOUT = 0.2


class LauncherError(RuntimeError):
    """启动器的可执行错误，统一以单行提示退出，不抛 traceback。"""


SignalFn = Callable[..., None]
WaitGoneFn = Callable[..., list[int]]
# 两者都只给测试注入用，真实实现（_signal_process / _wait_gone）的参数名与之对齐。


def describe_launcher_error(action: str, exc: LauncherError) -> None:
    """把错误报成一行 `[error]`，不要求每个调用点自己套前缀。"""
    print(f"[error] {action}：{exc}", file=sys.stderr, flush=True)


# --------------------------------------------------------------------------- 选项解析


@dataclass(frozen=True)
class Options:
    """一次启动请求的完整解析结果。"""

    mode: str
    host: str
    gpu: str
    gpu_pinned: bool
    ports: dict[str, int]
    scan_span: int
    vlm_engine: str
    vlm_memory_utilization: float
    vlm_data_parallel_size: int
    api_tier: str | None
    max_pages: int | None
    json_output: bool
    extra: tuple[str, ...] = field(default_factory=tuple)


def _positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("必须为正整数")
    return number


def _gpu_spec(value: str) -> str:
    """GPU 选择：单个索引、CSV 或 none（不固定可见设备）。"""
    spec = value.strip()
    if not spec:
        raise argparse.ArgumentTypeError("不能为空")
    if spec == "none":
        return spec
    for part in spec.split(","):
        if not part.strip().isdigit():
            raise argparse.ArgumentTypeError("只接受索引、索引 CSV 或 none")
    return spec


def resolve_vlm_engine(explicit: str) -> str:
    """引擎选择是静态规则，不在启动器进程里导入 vllm / lmdeploy 做探测。"""
    if explicit:
        return explicit
    if sys.platform == "darwin" and platform.machine() == "arm64":
        # ADR-0038：vllm-metal 无 Qwen2-VL 多模态适配，mlx 是该形态下唯一可用的独立服务引擎。
        return "mlx"
    if os.name == "nt" and shutil.which("nvidia-smi") is None:
        # Windows 无 NVIDIA 时没有可用的独立 VLM 服务，VLM 由 api-server 内联跑 llama.cpp。
        return "inline"
    return "auto"


def services_for_mode(mode: str, engine: str) -> tuple[str, ...]:
    """模式须拉的服务；engine=inline 时不拉独立 VLM 服务。"""
    if engine == "inline":
        return tuple(name for name in MODE_SERVICES[mode] if name != "vlm")
    return MODE_SERVICES[mode]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        # Windows 上由 setup.ps1 调用，帮助里不要报另一个平台的入口名。
        prog="setup.ps1" if os.name == "nt" else "setup.sh",
        description="MinerU 本地服务启动器（首次运行安装依赖，之后只启动）；不写 mode 时默认 api",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="\n".join(f"  {name:<8}{text}" for name, text in MODE_HELP.items()),
    )
    parser.add_argument(
        "mode",
        nargs="?",
        default=DEFAULT_MODE,
        choices=sorted(ALL_MODES),
        metavar="mode",
        help="服务模式：" + "/".join(sorted(ALL_MODES)),
    )
    parser.add_argument("--host", default=os.getenv("MINERU_HOST", "0.0.0.0"), help="服务监听地址，默认 0.0.0.0")
    parser.add_argument("--port", type=_positive_int, default=None, help="用户直接访问的服务端口（api / webui / vlm / router）")
    parser.add_argument(
        "--gpu",
        type=_gpu_spec,
        default=os.getenv("MINERU_GPU", DEFAULT_GPU),
        help="本服务独占的 GPU：索引 / CSV / none，默认 0（另一张卡留给其他服务）",
    )
    parser.add_argument(
        "--vlm-engine",
        default=os.getenv("MINERU_VLM_ENGINE", ""),
        metavar="engine",
        help="VLM 引擎：auto/vllm/lmdeploy/mlx/inline（inline = 不拉独立 VLM 服务；缺省按平台静态判定）",
    )
    parser.add_argument(
        "--vlm-memory",
        type=float,
        default=float(os.getenv("MINERU_GPU_MEMORY_UTILIZATION", "0.4")),
        help="VLM 服务的显存占用比例",
    )
    parser.add_argument(
        "--data-parallel",
        type=_positive_int,
        default=int(os.getenv("MINERU_DATA_PARALLEL_SIZE", "1")),
        help="VLM 数据并行副本数，单卡保持 1",
    )
    parser.add_argument("--tier", default=None, choices=["flash", "basic", "standard"], help="api-server 的能力档位")
    parser.add_argument("--max-pages", type=_positive_int, default=None, help="webui 单次解析的最多页数")
    parser.add_argument("--json", action="store_true", dest="json_output", help="status 以 JSON 输出")
    parser.add_argument(
        "--port-scan-span",
        type=_positive_int,
        default=int(os.getenv("MINERU_PORT_SCAN_SPAN", str(PORT_SCAN_SPAN_DEFAULT))),
        help="端口被占用时向后扫描的范围",
    )
    parser.add_argument("--extra", nargs=argparse.REMAINDER, default=[], help="透传给 --port 对应的 mineru-kit 子命令")
    return parser


def _validate_choices(parser: argparse.ArgumentParser, namespace: argparse.Namespace) -> None:
    """空字符串只用于“沿用平台默认”，不能当作引擎名透传给子命令。"""
    allowed: dict[str, Sequence[str | None]] = {
        "mode": sorted(ALL_MODES),
        "vlm_engine": ["", *VLM_ENGINES],
        "tier": [None, "flash", "basic", "standard"],
    }
    for dest, values in allowed.items():
        value = getattr(namespace, dest, None)
        if value not in values:
            option = "--" + dest.replace("_", "-")
            choices = ", ".join(repr(item) for item in values if item != "")
            print(
                f"{parser.prog}: error: argument {option}: invalid choice: {value!r} (choose from {choices})",
                file=sys.stderr,
            )
            parser.print_usage(sys.stderr)
            raise SystemExit(2)  # 与 argparse 的参数错误保持一致的退出码


def resolve_options(argv: list[str] | None = None) -> Options:
    parser = build_parser()
    namespace = parser.parse_args(argv)
    assert isinstance(namespace.mode, str)
    _validate_choices(parser, namespace)

    ports: dict[str, int] = {}
    for service, default_port in DEFAULT_PORTS.items():
        env_name = PORT_ENV_NAMES.get(service)
        raw = os.getenv(env_name) if env_name else None
        ports[service] = int(raw) if raw and raw.isdigit() else default_port
    vlm_engine = resolve_vlm_engine(str(namespace.vlm_engine or ""))
    if namespace.port is not None and namespace.mode in MODE_PORT_TARGET:
        ports[MODE_PORT_TARGET[namespace.mode]] = int(namespace.port)

    gpu = str(namespace.gpu)
    pinned = gpu != "none" and os.getenv("CUDA_VISIBLE_DEVICES") is None

    return Options(
        mode=namespace.mode,
        host=str(namespace.host),
        gpu=gpu,
        gpu_pinned=pinned,
        ports=ports,
        scan_span=int(namespace.port_scan_span),
        vlm_engine=vlm_engine,
        vlm_memory_utilization=float(namespace.vlm_memory),
        vlm_data_parallel_size=int(namespace.data_parallel),
        api_tier=namespace.tier,
        max_pages=namespace.max_pages,
        json_output=bool(namespace.json_output),
        extra=tuple(str(item) for item in (namespace.extra or [])),
    )


# --------------------------------------------------------------------------- 端口与可见设备


def _port_is_free(host: str, port: int) -> bool:
    """端口是否真的可用——connect 与 bind 两个信号都要看。

    bind 只回答「这个地址组合能不能占」。macOS/BSD 下，``:port`` 已被 ``127.0.0.1`` 占用时
    绑 ``0.0.0.0:port`` **仍然成功**（实测带不带 ``SO_REUSEADDR`` 都一样），只看 bind 会把
    「已有人监听」误报成可用，启动器于是把两个服务派到同一个端口，第二个起来就绑不上。
    connect 直接回答「有没有人在这个端口上监听」；两个信号任一表示占用就换下一个端口。
    """
    probe_host = "127.0.0.1" if host in {"", "0.0.0.0", "::"} else host
    try:
        with socket.create_connection((probe_host, port), timeout=_PORT_CONNECT_TIMEOUT):
            return False
    except OSError:
        pass
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def pick_port(preferred: int, span: int) -> int:
    """返回首选端口；被占用时在 span 范围内找第一个可绑定的端口。"""
    for port in range(preferred, preferred + span + 1):
        if _port_is_free("0.0.0.0", port):
            if port != preferred:
                print(f"[warn] :{preferred} 已被占用，改用 :{port}", file=sys.stderr, flush=True)
            return port
    raise LauncherError(f"在 {preferred}-{preferred + span} 范围内找不到可用端口")


def pick_ports(services: tuple[str, ...], options: Options) -> dict[str, int]:
    """按启动顺序依次选端口，避免后面的服务抢到前面尚未绑定的端口。"""
    taken: set[int] = set()
    chosen: dict[str, int] = {}
    for service in services:
        port = pick_port(options.ports[service], options.scan_span)
        while port in taken:
            port += 1
        taken.add(port)
        chosen[service] = port
    return chosen


def base_environment(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = dict(os.environ)
    # 不 source activate，但子进程需要 venv/bin 上的工具可执行文件：
    # 例如 vllm 的 JIT 编译会调用 ninja，不前置 PATH 会报 FileNotFoundError。
    bin_dir = os.path.dirname(sys.executable)
    env["VIRTUAL_ENV"] = os.environ.get("VIRTUAL_ENV") or os.path.dirname(bin_dir)
    env["PATH"] = os.pathsep.join([bin_dir, env.get("PATH", "")])
    env["MINERU_MODEL_SOURCE"] = os.getenv("MINERU_MODEL_SOURCE", "modelscope")
    env.update(extra or {})
    return env


def build_environment(options: Options, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = base_environment(extra)
    if options.gpu_pinned:
        # 只暴露选中的卡；api-server 的小模型与 vllm 共用同一张卡，另一张留给其他服务。
        env["CUDA_VISIBLE_DEVICES"] = options.gpu
    return env


# --------------------------------------------------------------------------- 服务定义


@dataclass(frozen=True)
class Service:
    """一个待拉起的子进程规格。"""

    name: str
    args: list[str]
    env: dict[str, str]
    port: int


# 启动器自己会传的 flag。用户用 --extra 再传同一个时，**用户的显式取值赢**——但这件事
# 必须显式做，不能指望「typer 恰好取最后一个」：那依赖子命令解析器的偶然行为，而且日志里
# 会出现 `--local-gpus 0 --local-gpus none` 这种自相矛盾的命令行，读的人无法判断真实生效值。
MANAGED_FLAGS: dict[str, tuple[str, ...]] = {
    "vlm": ("--engine", "--host", "--port", "--data-parallel-size", "--gpu-memory-utilization"),
    "api": ("--host", "--port", "--vlm-server-url", "--tier"),
    "webui": ("--server-name", "--server-port", "--enable-api", "--max-pages"),
    "router": ("--host", "--port", "--local-gpus"),
}


def merge_extra_args(name: str, args: list[str], extra: list[str]) -> tuple[list[str], list[str]]:
    """合入透传参数，返回最终命令行与「覆盖了什么」的说明。"""
    managed = MANAGED_FLAGS.get(name, ())
    supplied = {token for token in extra if token.startswith("-")}
    merged: list[str] = []
    notes: list[str] = []
    index = 0
    while index < len(args):
        token = args[index]
        if token in managed and token in supplied:
            index += 1
            if index < len(args) and not args[index].startswith("-"):
                notes.append(f"{token} {args[index]} → 由 --extra 指定")
                index += 1
            else:
                notes.append(f"{token} → 由 --extra 指定")
            continue
        merged.append(token)
        index += 1
    return [*merged, *extra], notes


def _kit_command(args: list[str]) -> list[str]:
    """固定用当前解释器的模块入口，避免 venv PATH 差异。"""
    return [sys.executable, "-m", "mineru.kit.main", *args]


def build_services(options: Options, ports: dict[str, int]) -> list[Service]:
    services: list[Service] = []
    wanted = services_for_mode(options.mode, options.vlm_engine)
    primary = MODE_PORT_TARGET[options.mode]
    for name in wanted:
        extra_env: dict[str, str] = {}
        args: list[str] = []
        if name == "vlm":
            args = ["vlm-server", "--engine", options.vlm_engine, "--host", options.host, "--port", str(ports["vlm"])]
            if options.vlm_engine != "mlx":
                # mlx-vlm 的 server 不接受 vllm 的调度参数。
                args += [
                    "--data-parallel-size",
                    str(options.vlm_data_parallel_size),
                    "--gpu-memory-utilization",
                    str(options.vlm_memory_utilization),
                ]
        elif name == "api":
            args = ["api-server", "--host", options.host, "--port", str(ports["api"])]
            if "vlm" in ports:
                args += ["--vlm-server-url", f"http://127.0.0.1:{ports['vlm']}/v1"]
            if options.api_tier:
                args += ["--tier", options.api_tier]
        elif name == "webui":
            args = ["webui", "--server-name", options.host, "--server-port", str(ports["webui"]), "--enable-api"]
            if options.max_pages:
                args += ["--max-pages", str(options.max_pages)]
            if "vlm" in ports:
                extra_env["MINERU_MODEL_VLM_SERVER_URL"] = f"http://127.0.0.1:{ports['vlm']}/v1"
        elif name == "router":
            args = ["router", "--host", options.host, "--port", str(ports["router"])]
            if options.gpu_pinned and options.gpu != "none":
                args += ["--local-gpus", options.gpu]
        if name == primary and options.extra:
            args, notes = merge_extra_args(name, args, list(options.extra))
            for note in notes:
                print(f"[info] {name}: {note}", flush=True)
        services.append(
            Service(name=name, args=_kit_command(args), env=build_environment(options, extra_env), port=ports[name])
        )
    return services


# --------------------------------------------------------------------------- 进程监管


_STOP_REQUESTED = False


def _handle_signal(signum: int, _frame: Any) -> None:  # noqa: ANN401 - signal handler 签名固定
    global _STOP_REQUESTED
    _STOP_REQUESTED = True
    print(f"\n[info] 收到信号 {signal.Signals(signum).name}，停止所有服务…", flush=True)


def _terminate(children: list[subprocess.Popen[bytes]]) -> None:
    for child in children:
        if child.poll() is None:
            child.terminate()
    deadline = time.monotonic() + 15
    for child in children:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            child.wait(remaining)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()


def supervise(services: list[Service]) -> int:
    """前台监管：任一子进程退出即停止其余进程。"""
    global _STOP_REQUESTED
    _STOP_REQUESTED = False
    children: list[tuple[str, subprocess.Popen[bytes]]] = []
    for service in services:
        print(f"[start] {service.name} on :{service.port}", flush=True)
        children.append((service.name, subprocess.Popen(service.args, env=service.env)))

    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    for sig in previous:
        signal.signal(sig, _handle_signal)
    code = 0
    try:
        while True:
            if _STOP_REQUESTED:
                code = 130
                break
            exited = [(name, child.poll()) for name, child in children if child.poll() is not None]
            if exited:
                name, exit_code = exited[0]
                code = int(exit_code) if exit_code is not None else 1
                print(f"[exit] {name} 已退出（code={exit_code}），停止其余服务", flush=True)
                break
            time.sleep(POLL_INTERVAL_SECONDS)
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        _terminate([child for _, child in children])
        print("[ok] 所有服务已停止", flush=True)
    return code


# --------------------------------------------------------------------------- status / install


def probe(port: int, path: str, timeout: float = 2.0) -> dict[str, Any]:
    """单个服务端点的只读探测；ok = 端口在听且返回不是 5xx。

    status 与 monitor 页共用这里的判定，避免两处各自算一次。
    """
    url = f"http://127.0.0.1:{port}{path}"
    result: dict[str, Any] = {"url": url, "listening": False, "status": None, "ok": False, "detail": "无监听"}
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            result["listening"] = True
    except OSError as exc:
        result["detail"] = f"无监听（{exc.__class__.__name__}）"
        return result
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - 固定 http URL
            result["status"] = response.status
            result["detail"] = f"HTTP {response.status}"
    except urllib.error.HTTPError as exc:
        result["status"] = exc.code
        result["detail"] = f"HTTP {exc.code}"
    except Exception as exc:  # noqa: BLE001 - 探测失败只影响展示
        result["detail"] = f"{exc.__class__.__name__}: {exc}"
    result["ok"] = bool(result["listening"] and (result["status"] or 0) < 500)
    return result


def status_report(options: Options) -> dict[str, Any]:
    services: list[dict[str, Any]] = []
    for name, default_port in DEFAULT_PORTS.items():
        port = options.ports[name]
        entry = probe(port, HEALTH_PATHS[name])
        entry.update({"name": name, "port": port})
        services.append(entry)
    return {"gpu": options.gpu, "gpu_pinned": options.gpu_pinned, "services": services}


def print_status(options: Options) -> int:
    report = status_report(options)
    if options.json_output:
        print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
        return 0 if any(item["ok"] for item in report["services"]) else 1
    gpu_note = (
        f"GPU {report['gpu']}（已固定可见设备）" if report["gpu_pinned"] else f"GPU {report['gpu']}（沿用环境中的可见设备）"
    )
    print(f"[status] {gpu_note}", flush=True)
    for item in report["services"]:
        flag = "up  " if item["ok"] else "down"
        print(f"  {flag} {item['name']:<7} http://127.0.0.1:{item['port']:<5} {item['detail']}", flush=True)
    return 0 if any(item["ok"] for item in report["services"]) else 1


def print_environment(options: Options) -> int:
    print(f"[info] python: {sys.executable}", flush=True)
    print(f"[info] mode  : {options.mode}", flush=True)
    print(f"[info] GPU   : {options.gpu}（pinned={options.gpu_pinned}）", flush=True)
    print(f"[info] model source: {os.getenv('MINERU_MODEL_SOURCE', 'modelscope')}", flush=True)
    code = subprocess.call([sys.executable, "-m", "mineru.kit.main", "version"])
    if code == 0:
        print("[ok] 依赖就绪。启动服务：./setup.sh api", flush=True)
    return code


# --------------------------------------------------------------------------- 入口


def _describe(options: Options) -> None:
    if options.mode in MODE_SERVICES:
        print(f"[info] mode: {options.mode}", flush=True)
        print(f"[info] host: {options.host}", flush=True)
        print(f"[info] vlm-engine: {options.vlm_engine}", flush=True)
        gpu_note = f"GPU {options.gpu}（其他卡不受影响）" if options.gpu_pinned else f"GPU {options.gpu}（沿用环境）"
        print(f"[info] {gpu_note}", flush=True)


# ---------------------------------------------------------------------------- 停止


def parse_process_table(text: str) -> list[tuple[int, str]]:
    """解析进程表，同时接受 `ps` 的空格分隔与 Windows 的 `pid|命令行`。"""
    table: list[tuple[int, str]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        pid_text, sep, args = line.partition("|") if "|" in line else line.partition(" ")
        if not sep:
            continue
        try:
            table.append((int(pid_text.strip()), args.strip()))
        except ValueError:
            continue
    return table


def is_service_process(args: str, checkout: Path) -> bool:
    """只认本 checkout 拉起的服务进程：两个条件缺一不可。

    只看 `mineru.kit.main` 会把同一台机器上其他 checkout 的服务一起杀掉；只看路径会把
    一个无关的命令行里碰巧写了这个路径的进程杀了。停止走错一个字节就是别人的任务丢了。
    """
    if KIT_PROCESS_MARKER not in args:
        return False
    marker = str(checkout.resolve()).rstrip("/\\")
    return f"{marker}/" in args or f"{marker}{os.sep}" in args


def find_service_processes(
    checkout: Path,
    *,
    table: list[tuple[int, str]] | None = None,
    exclude_pids: frozenset[int] = frozenset(),
) -> list[tuple[int, str]]:
    """本 checkout 已在跑的服务进程；重复启动的防护与停止共用这份归属判定。

    `exclude_pids` 默认只排掉自己——前台区分启动器和本进程很直接；后台启动时父子同现
    （launcher 与 kit.main 都带这两个特征）会被数成两组，因此调用方用父进程号补上这一格。
    """
    rows = table if table is not None else read_process_table()
    self_pids = set(exclude_pids) | {os.getpid()}
    return [(pid, args) for pid, args in rows if pid not in self_pids and is_service_process(args, checkout)]


def warn_if_already_running(
    checkout: Path,
    *,
    table: list[tuple[int, str]] | None = None,
    exclude_pids: frozenset[int] = frozenset(),
) -> int:
    """本 checkout 已有服务在跑就提醒一句，不拦启动。

    `exclude_pids` 必须透到 find_service_processes：前台启动时父进程就是正在运行的 launcher，
    不排除它每次正常启动都会自报「已有服务在跑」，防护直接失效。
    """
    try:
        targets = find_service_processes(checkout, table=table, exclude_pids=exclude_pids)
    except LauncherError as exc:
        # 防重复只是提醒，读不到进程表不该挡住启动。
        print(f"[warn] 无法确认是否已有服务在跑：{exc}", file=sys.stderr, flush=True)
        return 0
    if not targets:
        return 0
    script = "stop.ps1" if os.name == "nt" else "stop.sh"
    print(f"[warn] 本 checkout 已有 {len(targets)} 个服务进程在跑：{', '.join(str(pid) for pid, _ in targets)}", flush=True)
    print("[warn] 再次启动会再起一组服务，重复占用端口与显存。", flush=True)
    print(f"[warn] 如需使用更新后的代码与依赖，请用 ./{script} 停止后重新启动。", flush=True)
    return len(targets)


def read_process_table() -> list[tuple[int, str]]:
    """读取系统进程表；拿不到就报错，而不是默默当作“没在跑”。

    连进程表都读不了是环境限制（沙箱 / 缺 ps / 缺 powershell），报 `OSError`；跟
    命令自身报错合并成 LauncherError，调用方才能把「未知」和「没在跑」分开处理。
    """
    if os.name == "nt":
        query = 'Get-CimInstance Win32_Process | ForEach-Object { "$($_.ProcessId)|$($_.CommandLine)" }'
        command = ["powershell", "-NoProfile", "-Command", query]
    else:
        command = ["ps", "-eo", "pid=,args="]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError as exc:
        raise LauncherError(f"无法读取进程表（{exc}）") from exc
    if completed.returncode != 0:
        raise LauncherError(f"无法读取进程表（{completed.stderr.strip() or f'{command[0]} 退出 {completed.returncode}'}）")
    return parse_process_table(completed.stdout)


def service_modes(checkout: Path, *, table: list[tuple[int, str]] | None = None) -> set[str]:
    """本 checkout 在跑的服务对应的 mode 名；读不到进程表抛 LauncherError（未知 ≠ 没在跑）。

    从 kit.main 子命令反推：vlm-server 同时属于 api 与 all，webui 同理，因此只能给出集合，
    由调用方决定代用品（update.sh 选 restart 的目标 mode）。无法识别的子命令不进结果。
    """
    targets = find_service_processes(checkout, table=table)
    modes: set[str] = set()
    for _, args in targets:
        try:
            subcommand = args.split(f"{KIT_PROCESS_MARKER} ", 1)[1].split()[0]
        except IndexError:
            continue
        if subcommand in KIT_SUBCOMMAND_MODE:
            modes.add(KIT_SUBCOMMAND_MODE[subcommand])
    return modes


def stop_services(
    checkout: Path,
    *,
    grace: float = STOP_GRACE_SECONDS,
    table: list[tuple[int, str]] | None = None,
    signal_fn: SignalFn | None = None,
    wait_fn: WaitGoneFn | None = None,
) -> int:
    """本 checkout 的服务全部停下；本来就没在跑也算成功。

    拿不到进程表时返回 1 而不是继续：「停不掉」和「没在跑」是两回事，
    前者若被当成后者，restart 会在旧服务还活着的情况下再起一组。

    `signal_fn` / `table` / `wait_fn` 是给测试的注入口，不是运行时注册——真实调用一律走默认实现。
    """
    try:
        targets = find_service_processes(checkout, table=table)
    except LauncherError as exc:
        print(f"[stop] {exc}", file=sys.stderr, flush=True)
        return 1
    signal_process = signal_fn or _signal_process
    wait_gone = wait_fn or _wait_gone
    if not targets:
        print("[stop] 本 checkout 没有在跑的服务，什么也没做。", flush=True)
        return 0
    for pid, args in targets:
        print(f"[stop] TERM {pid}  {' '.join(args.split()[:5])}", flush=True)
        signal_process(pid, terminate=True)
    # 先确认是否真的还活着，再决定要不要 KILL——不看就发 KILL 会把已经退出的进程
    # 也算成"没响应"，日志里就多出一条假的强制记录。
    pids = sorted(pid for pid, _ in targets)
    stuck = wait_gone(pids, grace)
    for pid in stuck:
        print(f"[stop] KILL {pid}（{grace:g}s 内没退出）", flush=True)
        signal_process(pid, terminate=False)
    print(f"[stop] 已停止 {len(targets)} 个进程。", flush=True)
    return 0


def _wait_gone(pids: list[int], grace: float) -> list[int]:
    """等一轮 TERM 窗口，返回仍需强制的 pid。"""
    deadline = time.monotonic() + grace
    alive = set(pids)
    while alive:
        alive = {pid for pid in alive if _process_alive(pid)}
        if not alive or time.monotonic() >= deadline:
            break
        time.sleep(POLL_INTERVAL_SECONDS)
    return sorted(alive)


def _process_alive(pid: int) -> bool:
    if os.name == "nt":
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True, check=False).stdout
        return str(pid) in listed
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _signal_process(pid: int, *, terminate: bool) -> None:
    """TERM / KILL 的平台差子集中在这里；调用方不需要知道 Windows 用 taskkill。"""
    try:
        if os.name == "nt":
            command = ["taskkill", "/PID", str(pid), "/T"] + ([] if terminate else ["/F"])
            subprocess.run(command, capture_output=True, check=False)
        else:
            os.kill(pid, signal.SIGTERM if terminate else signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError) as exc:
        print(f"[stop] 跳过 {pid}：{exc}", file=sys.stderr, flush=True)


def restart_target_mode(running: set[str] | None) -> str:
    """restart 按在跑的服务反推目标 mode，反推不出用默认 mode。

    取「覆盖当前服务集的最小 mode」而不是固定优先级：{vlm, webui} 是 all，{vlm, api} 是 api
    （vlm 是 api 的一部分，多拉一个 webui 是凭空多拉服务）。未知子命令使集合变宽或
    没在跑时回退默认 mode，不静默不启。
    """
    if not running:
        return DEFAULT_MODE
    candidates = [name for name, services in MODE_SERVICES.items() if running <= set(services)]
    if not candidates:
        return DEFAULT_MODE
    return min(candidates, key=lambda name: (len(MODE_SERVICES[name]), name))


def _restart_argv(rest: list[str], target: str) -> list[str]:
    """restart 后面的启动选项加上反推出的目标 mode。

    mode 只有一个位置参数，因此目标补在开头；选项（`--gpu` / `--port` 等）原样透传。
    """
    return [target, *rest]


def main(
    argv: list[str] | None = None,
    *,
    checkout: Path | None = None,
    stop_fn: Callable[[Path], int] | None = None,
    modes_fn: Callable[[Path], set[str]] | None = None,
    relaunch: Callable[[list[str]], int] | None = None,
) -> int:
    root = Path(__file__).resolve().parents[2] if checkout is None else checkout
    stop = stop_services if stop_fn is None else stop_fn
    # modes_fn 的语义跟 service_modes 一致：抛 LauncherError = 未知（≠ 没在跑）。
    modes_of: Callable[[Path], set[str]] = modes_fn if modes_fn is not None else service_modes
    # 重入默认还是 main；测试需要断言「重启会跑哪条命令」而不拉起真实服务时注入替身。
    again = main if relaunch is None else relaunch

    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] in PASS_THROUGH_MODES:
        # 监控页属于包内实现（依赖 typer），不在启动器里再写一份，直接交给 mineru-kit。
        return subprocess.call([sys.executable, "-m", "mineru.kit.main", *raw], env=base_environment())
    if raw and raw[0] == RESTART_MODE:
        # 先停后启：未知（读不到进程表）不能当作「没在跑」，反推不出目标就不发 TERM，
        # 否则莫名停掉东西又拿默认 mode 猜一组服务。
        try:
            running = modes_of(root)
        except LauncherError as exc:
            describe_launcher_error("restart", exc)
            return 1
        if stop(root) != 0:
            return 1
        return again(_restart_argv(raw[1:], restart_target_mode(running)))
    try:
        options = resolve_options(argv)
    except SystemExit as exc:  # argparse / _validate_choices 已打印帮助或错误
        if isinstance(exc.code, int):
            return exc.code
        return 0 if exc.code is None else 2

    if options.mode == "stop":
        # 停止不依赖 mineru 包与任何已装依赖：根目录就是进程归属的依据。
        return stop(root)
    if options.mode == "modes":
        # 供 update.sh 重启前识别在跑的 mode：退出码 0 有 / 1 没有 / 2 读不到，stdout 是 mode 行。
        try:
            modes = modes_of(root)
        except LauncherError as exc:
            describe_launcher_error("modes", exc)
            return 2
        for mode in sorted(modes):
            print(mode)
        return 0 if modes else 1
    if options.mode == "status":
        return print_status(options)
    if options.mode == "install":
        return print_environment(options)

    # 重复启动防护：本 checkout 已有服务在跑就先提示（见 warn_if_already_running）。
    # 前台启动时父进程就是正在运行的 launcher，后台启动时父子同现，两种形态都靠排除父进程收敛。
    warn_if_already_running(root, exclude_pids=frozenset({os.getppid()}))

    _describe(options)
    wanted = services_for_mode(options.mode, options.vlm_engine)
    if not wanted:
        print(
            "[error] vlm 模式需要独立 VLM 服务，而当前引擎为 inline；改用 api 模式或 --vlm-engine vllm/lmdeploy。",
            file=sys.stderr,
        )
        return 1
    try:
        ports = pick_ports(wanted, options)
    except LauncherError as exc:
        print(f"[error] {exc}", file=sys.stderr, flush=True)
        return 1

    services = build_services(options, ports)
    if "vlm" in ports:
        print(f"[info] VLM 推理 → http://127.0.0.1:{ports['vlm']}/v1（首次运行会下载权重，约 2.15 GB）", flush=True)
    elif options.mode in {"api", "all"}:
        print("[info] VLM 内联运行（api-server 进程内，llama.cpp Vulkan/CPU）", flush=True)
    if options.mode in {"api", "webui", "all", "router"}:
        key = "api" if "api" in ports else "router" if "router" in ports else None
        if key:
            print(f"[info] V1 解析 API → http://127.0.0.1:{ports[key]}/v1/health", flush=True)
    if "webui" in ports:
        print(f"[info] Web UI → http://127.0.0.1:{ports['webui']}", flush=True)
    print("[info] Ctrl+C 停止全部服务", flush=True)

    try:
        return supervise(services)
    except KeyboardInterrupt:
        return 130


__all__ = [
    "DEFAULT_PORTS",
    "MODE_SERVICES",
    "LauncherError",
    "Options",
    "Service",
    "build_services",
    "main",
    "resolve_options",
    "services_for_mode",
    "status_report",
]


if __name__ == "__main__":
    raise SystemExit(main())
