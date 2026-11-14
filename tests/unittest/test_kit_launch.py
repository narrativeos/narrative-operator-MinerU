"""mineru/kit/launch.py 的静态映射与跨平台行为。

这些测试只用标准库（与 launch.py 同样的约束），并且不依赖具体平台：平台相关的分支
通过 monkeypatch 显式驱动，因此同一份测试在 Linux / macOS / Windows 上都成立。
"""

from __future__ import annotations

import ast
import os
import socket
import sys
from pathlib import Path

import pytest

from mineru.kit import launch
from mineru.kit.launch import Options, Service, build_services, resolve_options, services_for_mode

REPO_ROOT = Path(__file__).resolve().parents[2]

# 这些变量会进入 Options 的默认值，测试前一律清掉，避免开发机环境影响断言。
_ENV_VARS = (
    "MINERU_HOST",
    "MINERU_GPU",
    "MINERU_VLM_ENGINE",
    "MINERU_GPU_MEMORY_UTILIZATION",
    "MINERU_DATA_PARALLEL_SIZE",
    "MINERU_PORT_SCAN_SPAN",
    "MINERU_MODEL_SOURCE",
    "MINERU_GRADIO_PORT",
    "MINERU_API_PORT",
    "MINERU_OPENAI_PORT",
    "MINERU_ROUTER_PORT",
    "CUDA_VISIBLE_DEVICES",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def services(options: Options) -> list[Service]:
    """按模式拉起服务，端口直接取解析结果（测试里不扫描真实端口）。"""
    wanted = services_for_mode(options.mode, options.vlm_engine)
    return build_services(options, {name: options.ports[name] for name in wanted})


def flags(command: list[str]) -> list[str]:
    """剥掉 `<python> -m mineru.kit.main`，只看子命令与其参数。"""
    return command[command.index("-m") + 2 :]


def value_of(command_flags: list[str], option: str) -> str:
    return command_flags[command_flags.index(option) + 1]


# ── 静态映射 ──────────────────────────────────────────────────────────


def test_mode_tables_are_consistent() -> None:
    # 例外表来自生产侧常量，测试不再自己硬编一份（否则加一个只读 mode 就得改两处）。
    # restart 是「先停后启」的包装 mode，不直接对应一组服务，因此和只读 mode 一样排除在外。
    assert set(launch.MODE_SERVICES) == set(launch.MODE_HELP) - launch.NON_LAUNCH_MODES - {"restart"}
    assert launch.NON_LAUNCH_MODES <= set(launch.MODE_HELP)
    assert set(launch.MODE_SERVICES) == set(launch.MODE_PORT_TARGET)
    assert set(launch.PASS_THROUGH_MODES) <= set(launch.MODE_HELP)
    for mode, names in launch.MODE_SERVICES.items():
        assert names, mode
        assert set(names) <= set(launch.DEFAULT_PORTS), mode
        assert launch.MODE_PORT_TARGET[mode] in names, mode
    assert set(launch.DEFAULT_PORTS) == set(launch.HEALTH_PATHS) == set(launch.PORT_ENV_NAMES)


def test_restart_mode_is_a_static_entry() -> None:
    """restart 是静态 mode，不拉起新一组服务集合而是包装现有启动路径。"""
    assert launch.RESTART_MODE in launch.MODE_HELP
    assert launch.RESTART_MODE not in launch.MODE_SERVICES
    assert launch.RESTART_MODE not in launch.NON_LAUNCH_MODES
    assert launch.RESTART_MODE not in launch.PASS_THROUGH_MODES


def test_merge_extra_args_lets_explicit_value_win_without_duplicating() -> None:
    """--extra 与启动器自己那份冲突时只留一条，并且要说清覆盖了什么。"""
    args, notes = launch.merge_extra_args("router", ["router", "--local-gpus", "0", "--port", "8500"], ["--local-gpus", "none"])
    assert args == ["router", "--port", "8500", "--local-gpus", "none"]
    assert notes == ["--local-gpus 0 → 由 --extra 指定"]


def test_merge_extra_args_keeps_launcher_args_when_extra_is_unrelated() -> None:
    args, notes = launch.merge_extra_args("api", ["api-server", "--port", "8401"], ["--url-source", "allow-all"])
    assert args == ["api-server", "--port", "8401", "--url-source", "allow-all"]
    assert notes == []


def test_merge_extra_args_handles_flags_without_value() -> None:
    """布尔 flag 后面紧跟的是下一个 flag，不能把别人的值当自己的值吃掉。"""
    args, notes = launch.merge_extra_args("webui", ["webui", "--enable-api", "--max-pages", "80"], ["--enable-api"])
    assert args == ["webui", "--max-pages", "80", "--enable-api"]
    assert notes == ["--enable-api → 由 --extra 指定"]


def test_every_service_names_its_managed_flags() -> None:
    """静态映射：新加服务的启动器参数必须同时登记，否则 --extra 去重会静默失效。"""
    assert set(launch.MANAGED_FLAGS) == {"vlm", "api", "webui", "router"}


def test_parse_process_table_accepts_both_dialects() -> None:
    """POSIX 的 `pid args` 与 Windows 的 `pid|命令行` 都要能读。"""
    table = launch.parse_process_table("  12 api-server --port 8401\n34|python -m mineru.kit.main router\nbroken line\n")
    assert table == [(12, "api-server --port 8401"), (34, "python -m mineru.kit.main router")]


def test_is_service_process_requires_marker_and_this_checkout(tmp_path: Path) -> None:
    """两个特征缺一不可，否则另一台 checkout 的服务会被误杀。"""
    checkout = tmp_path / "mineru"
    checkout.mkdir()
    mine = f"{checkout}/.venv/bin/python -m mineru.kit.main api-server --port 8401"
    other = "/srv/other-checkout/.venv/bin/python -m mineru.kit.main api-server --port 8401"
    assert launch.is_service_process(mine, checkout)
    assert not launch.is_service_process(other, checkout)
    # 命令行里只是提到了这个路径，但不是 mineru-kit 进程。
    assert not launch.is_service_process(f"tail -f {checkout}/server.log", checkout)


# ── 重复启动防护 ───────────────────────────────────────────────────────


def test_warn_if_already_running_lists_conflicting_pids(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """命中本 checkout 的在跑服务时要给出 pid 与停后重启的指引。"""
    checkout = tmp_path / "mineru"
    checkout.mkdir()
    mine = f"{checkout}/.venv/bin/python -m mineru.kit.main api-server --port 8401"
    foreign = "/srv/other/.venv/bin/python -m mineru.kit.main api-server --port 8401"
    assert launch.warn_if_already_running(checkout, table=[(999_999, mine), (999_998, foreign)]) == 1
    out = capsys.readouterr().out
    assert "999999" in out and "999998" not in out
    assert "stop" in out


def test_warn_if_already_running_quiet_when_nothing_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert launch.warn_if_already_running(tmp_path, table=[]) == 0
    assert capsys.readouterr().out == ""


def test_warn_if_already_running_skips_self_and_excluded(tmp_path: Path) -> None:
    """自己与被排除的 pid 不算冲突，否则每次启动都会自报冲突。

    前台启动时父进程就是正在运行的 launcher，后台启动时父子同现，两种形态都靠
    排除 pid 收敛；不排就是每个正常启动都会提示「已有服务在跑」，防护直接失效。
    """
    checkout = tmp_path / "mineru"
    checkout.mkdir()
    mine = f"{checkout}/.venv/bin/python -m mineru.kit.main api-server --port 8401"
    parent = os.getppid()
    assert launch.warn_if_already_running(checkout, table=[(parent, mine)], exclude_pids=frozenset({parent})) == 0
    # 自己的 pid 同样永远不算冲突（后台启动时父子同现）。
    assert launch.warn_if_already_running(checkout, table=[(os.getpid(), mine)]) == 0
    # 换一个不属于自己/父进程的 pid 就是真冲突。
    assert launch.warn_if_already_running(checkout, table=[(999_997, mine)]) == 1


def test_warn_if_already_running_never_blocks_launch(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """读不到进程表只提醒一句，不阻断启动。"""

    def boom() -> list[tuple[int, str]]:
        raise launch.LauncherError("ps 不可用")

    monkeypatch.setattr(launch, "read_process_table", boom)
    assert launch.warn_if_already_running(tmp_path) == 0
    assert "无法确认" in capsys.readouterr().err


def test_service_modes_maps_subcommands_and_reports_unknown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """mode 反推只认已知子命令；读不到进程表是「未知」（抛错），不能当作「没在跑」。"""
    checkout = tmp_path / "mineru"
    checkout.mkdir()
    table = [
        (11, f"{checkout}/.venv/bin/python -m mineru.kit.main api-server --port 8401"),
        (12, f"{checkout}/.venv/bin/python -m mineru.kit.main vlm-server --port 8402"),
        (13, f"{checkout}/.venv/bin/python -m mineru.kit.main something-new"),
    ]
    assert launch.service_modes(checkout, table=table) == {"api", "vlm"}

    def boom() -> list[tuple[int, str]]:
        raise launch.LauncherError("ps 不可用")

    monkeypatch.setattr(launch, "read_process_table", boom)
    with pytest.raises(launch.LauncherError):
        launch.service_modes(checkout)


def test_restart_relaunches_the_mode_that_was_running() -> None:
    """restart 先停后启，目标 mode 由在跑的服务反推，启动选项原样透传。"""
    calls: list[list[str]] = []

    def fake_stop(checkout: Path) -> int:
        calls.append(["stop"])
        return 0

    def record(argv: list[str]) -> int:
        calls.append(argv)
        return 0

    assert launch.main(["restart", "--gpu", "1"], stop_fn=fake_stop, modes_fn=lambda c: {"api", "vlm"}, relaunch=record) == 0
    assert calls == [["stop"], ["api", "--gpu", "1"]]

    calls.clear()

    def vlm_and_webui(checkout: Path) -> set[str]:
        return {"vlm", "webui"}

    rebuilt = launch.main(["restart", "--port", "8500"], stop_fn=fake_stop, modes_fn=vlm_and_webui, relaunch=record)
    assert rebuilt == 0
    assert calls == [["stop"], ["all", "--port", "8500"]]


def test_restart_aborts_when_stop_or_probe_fails() -> None:
    """反推不出或停不掉都不启：避免莫名停掉东西，也避免旧服务还占着端口时拉起第二组。"""
    calls: list[str] = []

    def stop_ok(checkout: Path) -> int:
        calls.append("stop")
        return 0

    def stop_fails(checkout: Path) -> int:
        calls.append("stop")
        return 1

    def record(argv: list[str]) -> int:
        calls.append("launch")
        return 0

    def unknown(checkout: Path) -> set[str]:
        raise launch.LauncherError("ps 不可用")

    assert launch.main(["restart"], stop_fn=stop_ok, modes_fn=unknown, relaunch=record) == 1
    assert calls == []  # 未知目标就不发 TERM

    calls.clear()
    assert launch.main(["restart"], stop_fn=stop_fails, modes_fn=lambda c: set(), relaunch=record) == 1
    assert calls == ["stop"]  # 停不掉就不再重入，否则就是两组服务抢端口


def test_modes_and_restart_share_the_probe() -> None:
    """update.sh 用退出码分支，因此 modes 的「未知」必须落到 2 并且 restart 同样会拒绝。"""
    calls: list[str] = []

    def unknown(checkout: Path) -> set[str]:
        raise launch.LauncherError("ps 不可用")

    assert launch.main(["modes"], modes_fn=unknown) == 2
    assert launch.main(["restart"], stop_fn=lambda c: calls.append("stop") or 0, modes_fn=unknown, relaunch=lambda a: 0) == 1
    assert calls == []


def test_restart_aborts_when_stop_fails() -> None:
    """停不掉就不启，否则旧服务还在占端口时又拉起一组。"""
    calls: list[str] = []

    def stop_fails(checkout: Path) -> int:
        calls.append("stop")
        return 1

    code = launch.main(
        ["restart"],
        stop_fn=stop_fails,
        modes_fn=lambda c: set(),
        relaunch=lambda argv: calls.append("launch") or 0,
    )
    assert code == 1
    assert calls == ["stop"]


def test_restart_target_mode_picks_the_narrowest_covering_mode() -> None:
    """反推取覆盖当前服务集的最小 mode；反推不出时宁可用默认 mode，不凭空多拉服务。"""
    assert launch.restart_target_mode({"vlm", "webui"}) == "all"
    assert launch.restart_target_mode({"vlm", "api"}) == "api"
    assert launch.restart_target_mode({"vlm"}) == "vlm"
    assert launch.restart_target_mode({"webui"}) == "webui"
    assert launch.restart_target_mode({"router"}) == "router"
    # 没有 mode 恰好覆盖这个集合（未知子命令使集合变宽）：用默认 mode，不拿超集猜。
    assert launch.restart_target_mode({"api", "router"}) == launch.DEFAULT_MODE
    # 空集 = 本就没在跑，同样走默认 mode，而不是按「服务数最少」猜一个。
    assert launch.restart_target_mode(set()) == launch.DEFAULT_MODE


def test_modes_mode_reports_running_services(capsys: pytest.CaptureFixture[str]) -> None:
    """modes 用退出码区分三种结论（0 有 / 1 没有 / 2 未知），update.sh 才能放心分支。"""
    assert launch.main(["modes"], modes_fn=lambda c: {"api", "vlm"}) == 0
    assert capsys.readouterr().out.split() == ["api", "vlm"]

    assert launch.main(["modes"], modes_fn=lambda c: set()) == 1
    assert capsys.readouterr().out == ""

    def unknown(checkout: Path) -> set[str]:
        raise launch.LauncherError("ps 不可用")

    assert launch.main(["modes"], modes_fn=unknown) == 2
    assert "ps 不可用" in capsys.readouterr().err


def test_stop_services_is_quiet_and_clean_when_nothing_runs(tmp_path: Path) -> None:
    called: list[tuple[int, bool]] = []
    assert launch.stop_services(tmp_path, table=[], signal_fn=lambda pid, terminate: called.append((pid, terminate))) == 0
    assert called == []


def test_stop_services_signals_only_this_checkout(tmp_path: Path) -> None:
    """命中的一律 TERM；别的 checkout 一个字节都不碰。"""
    checkout = tmp_path / "mineru"
    checkout.mkdir()
    mine = f"{checkout}/.venv/bin/python -m mineru.kit.main api-server --port 8401"
    foreign = "/srv/other/.venv/bin/python -m mineru.kit.main api-server --port 8402"
    signals: list[tuple[int, bool]] = []
    code = launch.stop_services(
        checkout,
        grace=0.0,
        table=[(999_999, mine), (999_998, foreign)],
        signal_fn=lambda pid, terminate: signals.append((pid, terminate)),
    )
    assert code == 0
    assert signals == [(999_999, True)]


def test_launch_module_imports_only_stdlib() -> None:
    """status 必须在依赖尚未安装时可用，因此模块级不得导入项目内或重依赖。"""
    tree = ast.parse((REPO_ROOT / "mineru" / "kit" / "launch.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] in sys.stdlib_module_names, alias.name
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "launch.py 不应导入 mineru 包内其他模块"
            assert (node.module or "").split(".")[0] in sys.stdlib_module_names


def test_bootstrap_scripts_hold_no_service_logic() -> None:
    """环境引导脚本只负责 bootstrap，模式表与端口只能出现在 launch.py 里。"""
    for name in ("setup.sh", "setup.ps1"):
        text = (REPO_ROOT / name).read_text(encoding="utf-8")
        for forbidden in ("api-server", "vlm-server", "8400", "8401", "8402", "CUDA_VISIBLE_DEVICES"):
            assert forbidden not in text, f"{name} 里不应出现服务逻辑 {forbidden}"


# ── 命令构造 ──────────────────────────────────────────────────────────


def test_api_mode_chains_local_vlm_server() -> None:
    built = services(resolve_options(["api"]))
    assert [service.name for service in built] == ["vlm", "api"]

    vlm_flags, api_flags = flags(built[0].args), flags(built[1].args)
    assert vlm_flags[:2] == ["vlm-server", "--engine"]
    assert value_of(vlm_flags, "--port") == str(built[0].port)
    assert api_flags[:2] == ["api-server", "--host"]
    assert value_of(api_flags, "--vlm-server-url") == f"http://127.0.0.1:{built[0].port}/v1"
    # 子进程固定用当前解释器的模块入口，不依赖 venv 是否在 PATH 上。
    assert built[1].args[:4] == [sys.executable, "-m", "mineru.kit.main", "api-server"]


def test_single_gpu_stays_the_default_topology() -> None:
    """vllm 引擎下的默认并行拓扑：单数据并行 ＋ 0.4 显存占比。

    引擎按平台解析（darwin/arm64 → mlx，见 ADR-0038），而 mlx 的 server 不接受 vllm 的调度
    参数，所以这条断言必须**显式钉住 vllm**——否则它随平台变红，量的不是拓扑而是这台机器。
    """
    vlm_flags = flags(services(resolve_options(["api", "--vlm-engine", "vllm"]))[0].args)
    assert value_of(vlm_flags, "--data-parallel-size") == "1"
    assert value_of(vlm_flags, "--gpu-memory-utilization") == "0.4"


def test_mlx_engine_omits_vllm_scheduling_flags() -> None:
    """mlx 分支不发 vllm 的调度参数——上面那条拓扑断言因此必须钉引擎。"""
    vlm_flags = flags(services(resolve_options(["api", "--vlm-engine", "mlx"]))[0].args)
    assert "--data-parallel-size" not in vlm_flags
    assert "--gpu-memory-utilization" not in vlm_flags


def test_all_mode_points_webui_at_vlm_server() -> None:
    built = services(resolve_options(["all"]))
    assert [service.name for service in built] == ["vlm", "webui"]
    assert built[1].env["MINERU_MODEL_VLM_SERVER_URL"] == f"http://127.0.0.1:{built[0].port}/v1"
    assert "--enable-api" in flags(built[1].args)


def test_webui_mode_runs_alone_without_vlm_url() -> None:
    built = services(resolve_options(["webui"]))
    assert [service.name for service in built] == ["webui"]
    assert "MINERU_MODEL_VLM_SERVER_URL" not in built[0].env


def test_router_mode_pins_local_gpus() -> None:
    router_flags = flags(services(resolve_options(["router"]))[0].args)
    assert router_flags[:2] == ["router", "--host"]
    assert value_of(router_flags, "--local-gpus") == "0"


def test_port_option_targets_the_user_facing_service() -> None:
    api_mode = {service.name: service.port for service in services(resolve_options(["api", "--port", "9101"]))}
    assert api_mode == {"vlm": 8402, "api": 9101}

    all_mode = {service.name: service.port for service in services(resolve_options(["all", "--port", "9100"]))}
    assert all_mode == {"vlm": 8402, "webui": 9100}


def test_extra_flags_go_to_the_primary_service() -> None:
    built = services(resolve_options(["api", "--extra", "--concurrency", "4"]))
    assert value_of(flags(built[1].args), "--concurrency") == "4"
    assert "--concurrency" not in flags(built[0].args)


def test_tier_and_max_pages_are_forwarded() -> None:
    api_flags = flags(services(resolve_options(["api", "--tier", "flash"]))[1].args)
    assert value_of(api_flags, "--tier") == "flash"
    webui_flags = flags(services(resolve_options(["webui", "--max-pages", "50"]))[0].args)
    assert value_of(webui_flags, "--max-pages") == "50"


# ── GPU 与 PATH ───────────────────────────────────────────────────────


def test_gpu_defaults_to_one_card_and_pins_children() -> None:
    for service in services(resolve_options(["api"])):
        assert service.env["CUDA_VISIBLE_DEVICES"] == "0"


def test_gpu_selection_moves_or_releases_the_pin() -> None:
    assert services(resolve_options(["api", "--gpu", "1"]))[0].env["CUDA_VISIBLE_DEVICES"] == "1"
    assert "CUDA_VISIBLE_DEVICES" not in services(resolve_options(["api", "--gpu", "none"]))[0].env


def test_preexisting_visible_device_env_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1")
    options = resolve_options(["api"])
    assert options.gpu_pinned is False
    assert services(options)[0].env["CUDA_VISIBLE_DEVICES"] == "1"


def test_multi_gpu_csv_is_accepted_for_router() -> None:
    router_flags = flags(services(resolve_options(["router", "--gpu", "0,1"]))[0].args)
    assert value_of(router_flags, "--local-gpus") == "0,1"


def test_invalid_gpu_spec_is_rejected() -> None:
    with pytest.raises(SystemExit):
        resolve_options(["api", "--gpu", "all"])


def test_venv_bin_is_first_on_path() -> None:
    """vllm 的 JIT 会调用 venv 里的 ninja 等工具；PATH 不前置就会 FileNotFoundError。"""
    env = services(resolve_options(["api"]))[0].env
    assert env["PATH"].split(os.pathsep)[0] == os.path.dirname(sys.executable)
    assert Path(env["VIRTUAL_ENV"]) == Path(sys.executable).parent.parent


# ── 引擎选择（静态规则） ─────────────────────────────────────────────


def test_explicit_engine_always_wins() -> None:
    assert resolve_options(["api", "--vlm-engine", "vllm"]).vlm_engine == "vllm"
    assert resolve_options(["api", "--vlm-engine", "inline"]).vlm_engine == "inline"


def test_invalid_option_values_fail_cleanly(capsys: pytest.CaptureFixture[str]) -> None:
    """参数错误只报一行，不能变成 traceback。"""
    for argv in (["banana"], ["api", "--vlm-engine", "trt-llm"], ["api", "--gpu", "all"]):
        assert launch.main(argv) == 2, argv
        err = capsys.readouterr().err
        assert "error:" in err and "Traceback" not in err


def test_darwin_arm64_defaults_to_mlx(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(launch.platform, "machine", lambda: "arm64")
    assert launch.resolve_vlm_engine("") == "mlx"


def test_windows_engine_follows_nvidia_smi(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(launch.shutil, "which", lambda _name: None)
    assert launch.resolve_vlm_engine("") == "inline"
    monkeypatch.setattr(launch.shutil, "which", lambda _name: r"C:\Windows\System32\nvidia-smi.exe")
    assert launch.resolve_vlm_engine("") == "auto"


def test_linux_defaults_to_auto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "name", "posix")
    assert launch.resolve_vlm_engine("") == "auto"


def test_inline_mode_drops_the_standalone_vlm_service() -> None:
    assert services_for_mode("api", "inline") == ("api",)
    assert services_for_mode("all", "inline") == ("webui",)
    assert services_for_mode("vlm", "inline") == ()
    assert "--vlm-server-url" not in flags(services(resolve_options(["api", "--vlm-engine", "inline"]))[0].args)


# ── 端口与探测 ────────────────────────────────────────────────────────


def _bound_free_port() -> tuple[int, socket.socket]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    return int(sock.getsockname()[1]), sock


def test_pick_port_moves_past_a_busy_port() -> None:
    port, holder = _bound_free_port()
    with holder:
        holder.listen(1)
        assert launch.pick_port(port, 8) > port
    assert launch.pick_port(port, 8) == port


def test_pick_ports_never_assigns_the_same_port_twice() -> None:
    options = resolve_options(["api"])
    port, holder = _bound_free_port()
    with holder:
        options.ports["vlm"] = port
        options.ports["api"] = port
        chosen = launch.pick_ports(("vlm", "api"), options)
    assert len(set(chosen.values())) == 2


def test_status_probe_reports_a_closed_port() -> None:
    port, holder = _bound_free_port()
    holder.close()
    result = launch.probe(port, "/v1/health", timeout=0.5)
    assert result["listening"] is False
    assert result["status"] is None
    # ok 由 probe 自己给出，status 与 monitor 页共用同一个判定。
    assert result["ok"] is False
    assert set(launch.probe(port, "/v1/health")) == {"url", "listening", "status", "ok", "detail"}


def test_status_report_covers_every_service() -> None:
    report = launch.status_report(resolve_options(["status"]))
    assert [item["name"] for item in report["services"]] == list(launch.DEFAULT_PORTS)
    assert all({"name", "port", "url", "listening", "ok"} <= set(item) for item in report["services"])


# ── 进程监管 ──────────────────────────────────────────────────────────


def _service(name: str, code: str, port: int) -> Service:
    return Service(name=name, args=[sys.executable, "-c", code], env=dict(os.environ), port=port)


def test_supervise_stops_siblings_when_one_exits(tmp_path: Path) -> None:
    marker = tmp_path / "alive"
    keep_alive = f"import pathlib,time;pathlib.Path(r'{marker}').write_text('1',encoding='utf-8');time.sleep(30)"
    code = launch.supervise([_service("vlm", "pass", 8402), _service("api", keep_alive, 8401)])
    # 退出码原样传递（子进程正常退出不应被抹成失败），另一个服务则被停掉。
    assert code == 0
    assert marker.exists(), "另一个服务应当已经被拉起过"


def test_supervise_reports_the_child_exit_code() -> None:
    assert launch.supervise([_service("vlm", "raise SystemExit(3)", 8402)]) == 3


def test_supervise_uses_separate_processes(tmp_path: Path) -> None:
    pid_file = tmp_path / "pid"
    code = launch.supervise(
        [_service("vlm", f"import os,pathlib;pathlib.Path(r'{pid_file}').write_text(str(os.getpid()))", 8402)]
    )
    assert code == 0
    assert int(pid_file.read_text(encoding="utf-8")) != os.getpid()


def test_supervise_resets_the_stop_flag_between_runs() -> None:
    launch._STOP_REQUESTED = True  # noqa: SLF001 - 上一轮的信号不应污染下一轮
    assert launch.supervise([_service("vlm", "raise SystemExit(4)", 8402)]) == 4


# ── 入口 ──────────────────────────────────────────────────────────────


def test_default_mode_is_api() -> None:
    assert resolve_options([]).mode == "api"
    assert resolve_options(["webui"]).mode == "webui"


def test_unknown_mode_exits_without_traceback(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as excinfo:
        resolve_options(["banana"])
    assert excinfo.value.code != 0
    assert "Traceback" not in capsys.readouterr().err


def test_main_dispatches_read_only_mode(capsys: pytest.CaptureFixture[str]) -> None:
    assert launch.main(["status"]) in (0, 1)
    assert "[status]" in capsys.readouterr().out


def test_monitor_mode_is_passed_through_to_the_kit_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str]] = []

    def fake_call(cmd: list[str], **_kwargs: object) -> int:
        calls.append(cmd)
        return 0

    monkeypatch.setattr(launch.subprocess, "call", fake_call)
    assert launch.main(["monitor", "--view", "jobs"]) == 0
    assert calls == [[sys.executable, "-m", "mineru.kit.main", "monitor", "--view", "jobs"]]


def test_monitor_mode_is_not_a_service_launcher() -> None:
    assert "monitor" not in launch.MODE_SERVICES and "monitor" in launch.MODE_HELP
    assert "monitor" in launch.PASS_THROUGH_MODES
