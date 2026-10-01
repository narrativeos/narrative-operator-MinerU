//! 本地服务进程监管：api-server（必需）与 vlm-server（按平台计划）。
//!
//! 只通过 `mineru-kit` 公开 CLI 启动服务，不导入任何 Python 私有模块。

use std::fs::File;
use std::io::{BufRead, BufReader, Write};
use std::net::TcpStream;
use std::process::{Child, Command, Stdio};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

#[cfg(unix)]
use std::os::unix::process::CommandExt;

use serde::Serialize;

use crate::platform::PlatformInfo;
use crate::runtime::RuntimePaths;

/// 服务日志环形缓冲，由监管线程与子进程输出读取线程共享。
type LogBuffer = Arc<Mutex<Vec<String>>>;
/// 持久化日志文件句柄（共享）：前端缓冲丢失时仍可从磁盘排查真实报错。
type LogSink = Arc<Mutex<Option<File>>>;

const LOG_LIMIT: usize = 500;

fn append_log(logs: &LogBuffer, sink: &LogSink, line: String) {
    {
        let mut guard = logs.lock().unwrap();
        guard.push(line.clone());
        if guard.len() > LOG_LIMIT {
            let drain = guard.len() - LOG_LIMIT;
            guard.drain(..drain);
        }
    }
    if let Some(file) = sink.lock().unwrap().as_mut() {
        let _ = writeln!(file, "{line}");
    }
}

/// 服务子进程及其输出读取线程。
struct ManagedProc {
    child: Child,
    readers: Vec<JoinHandle<()>>,
}

impl ManagedProc {
    fn is_alive(&mut self) -> bool {
        self.child.try_wait().map(|s| s.is_none()).unwrap_or(false)
    }

    /// 等待进程退出且输出读取线程收尾，确保日志缓冲/文件已写全。
    fn wait_drained(&mut self) {
        let _ = self.child.wait();
        for handle in self.readers.drain(..) {
            let _ = handle.join();
        }
    }
}

/// 启动服务子进程。
///
/// - cwd 显式设为运行时根目录：GUI 应用的 cwd 是 `/`（不可写），api-server 的
///   `--upload-dir` 空值会被 click 按 cwd 做可写校验并直接退出。
/// - 捕获 stdout/stderr 写入日志环形缓冲与持久化文件，进程异常退出时前端能看到真实报错。
/// - Unix 上把子进程放入独立进程组（pgid == 子进程 pid），停止时整组清理，
///   避免 mineru-kit 派生的孙进程（uvicorn worker 等）残留占端口。
fn spawn_service(
    program: &std::path::Path,
    args: &[&str],
    env: &[(&str, &str)],
    cwd: &std::path::Path,
    logs: &LogBuffer,
    sink: &LogSink,
) -> Result<ManagedProc, String> {
    let mut cmd = Command::new(program);
    cmd.args(args)
        .envs(env.iter().copied())
        .current_dir(cwd)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(unix)]
    unsafe {
        // 注意：Rust 1.93+ 中方法名为 pre_exec（旧名 preexec_fn 已移除）。
        cmd.pre_exec(|| {
            libc::setpgid(0, 0);
            Ok(())
        });
    }
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("failed to spawn {:?}: {e}", program.file_name().unwrap_or_default()))?;
    let mut readers = Vec::new();
    if let Some(stdout) = child.stdout.take() {
        readers.push(spawn_log_reader(stdout, logs.clone(), sink.clone()));
    }
    if let Some(stderr) = child.stderr.take() {
        readers.push(spawn_log_reader(stderr, logs.clone(), sink.clone()));
    }
    Ok(ManagedProc { child, readers })
}

/// 读取子进程输出流，逐行写入日志环形缓冲与持久化文件；流关闭（进程退出）后线程结束。
fn spawn_log_reader(
    stream: impl std::io::Read + Send + 'static,
    logs: LogBuffer,
    sink: LogSink,
) -> JoinHandle<()> {
    std::thread::spawn(move || {
        let reader = BufReader::new(stream);
        for line in reader.lines() {
            match line {
                Ok(text) => append_log(&logs, &sink, text),
                Err(_) => break,
            }
        }
    })
}

/// 终止服务进程（含其派生的整个进程组），并等待输出读取线程收尾。
fn kill_service(proc: &mut ManagedProc) {
    let pid = proc.child.id();
    #[cfg(unix)]
    {
        // 先 SIGTERM 整组，等待 3 秒，仍存活则 SIGKILL。
        unsafe {
            libc::kill(-(pid as i32), libc::SIGTERM);
        }
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline {
            if proc.child.try_wait().ok().flatten().is_some() {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        unsafe {
            libc::kill(-(pid as i32), libc::SIGKILL);
        }
        proc.wait_drained();
    }
    #[cfg(windows)]
    {
        // taskkill /T 递归终止进程树。
        let _ = Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .output();
        proc.wait_drained();
    }
}

const API_PORT_START: u16 = 8401;
const VLM_PORT_START: u16 = 8402;
const PORT_SCAN_SPAN: u16 = 98;
const HEALTH_TIMEOUT: Duration = Duration::from_secs(180);
/// 本会话服务进程的 PID 记录文件（`<base>/run/services.json`），供下次启动清理残留。
const PID_FILE: &str = "services.json";
/// 残留进程收到 SIGTERM 后等待优雅退出的宽限期，超时则 SIGKILL。
const STALE_KILL_GRACE: Duration = Duration::from_secs(3);
/// 清理后等待端口释放的最长时间。
const STALE_PORT_FREE_TIMEOUT: Duration = Duration::from_secs(5);

/// 上一次会话启动的服务进程记录（用于启动时清理）。
#[derive(Debug, Default, serde::Deserialize)]
struct StaleServices {
    api_pid: Option<u32>,
    vlm_pid: Option<u32>,
    api_port: Option<u16>,
    vlm_port: Option<u16>,
}

fn pid_file_path(paths: &RuntimePaths) -> std::path::PathBuf {
    paths.base.join("run").join(PID_FILE)
}

fn remove_pid_file(paths: &RuntimePaths) {
    let _ = std::fs::remove_file(pid_file_path(paths));
}

/// 写入本会话服务进程的 PID 文件（下次启动时据此精确清理残留）。
fn write_pid_file(paths: &RuntimePaths, api_pid: u32, vlm_pid: Option<u32>, api_port: u16, vlm_port: Option<u16>) {
    let path = pid_file_path(paths);
    if let Some(dir) = path.parent() {
        let _ = std::fs::create_dir_all(dir);
    }
    let value = serde_json::json!({
        "api_pid": api_pid,
        "vlm_pid": vlm_pid,
        "api_port": api_port,
        "vlm_port": vlm_port,
    });
    if let Ok(text) = serde_json::to_string_pretty(&value) {
        let _ = std::fs::write(&path, text);
    }
}

#[cfg(unix)]
fn pid_alive(pid: u32) -> bool {
    unsafe { libc::kill(pid as i32, 0) == 0 }
}

#[cfg(unix)]
fn pid_command(pid: u32) -> Option<String> {
    let out = Command::new("ps").args(["-p", &pid.to_string(), "-o", "command="]).output().ok()?;
    if out.status.success() {
        Some(String::from_utf8_lossy(&out.stdout).trim().to_string())
    } else {
        None
    }
}

#[cfg(unix)]
fn port_listener_pids(port: u16) -> Vec<u32> {
    let out = match Command::new("lsof").args(["-ti", &format!("tcp:{port}"), "-sTCP:LISTEN"]).output() {
        Ok(out) => out,
        Err(_) => return Vec::new(),
    };
    String::from_utf8_lossy(&out.stdout)
        .lines()
        .filter_map(|line| line.trim().parse().ok())
        .collect()
}

/// 终止残留进程：若是本应用启动的进程组（pgid == pid）则整组终止，否则只终止进程本身。
#[cfg(unix)]
fn kill_stale_process(pid: u32) {
    let pgid = unsafe { libc::getpgid(pid as i32) };
    let target = if pgid == pid as i32 { -(pid as i32) } else { pid as i32 };
    unsafe {
        libc::kill(target, libc::SIGTERM);
    }
    let deadline = Instant::now() + STALE_KILL_GRACE;
    while Instant::now() < deadline && pid_alive(pid) {
        std::thread::sleep(Duration::from_millis(100));
    }
    if pid_alive(pid) {
        unsafe {
            libc::kill(target, libc::SIGKILL);
        }
    }
}

#[cfg(windows)]
fn pid_alive(pid: u32) -> bool {
    let out = match Command::new("tasklist").args(["/NH", "/FI", &format!("PID eq {pid}")]).output() {
        Ok(out) => out,
        Err(_) => return false,
    };
    String::from_utf8_lossy(&out.stdout).contains(&pid.to_string())
}

#[cfg(windows)]
fn pid_command(pid: u32) -> Option<String> {
    let out = Command::new("powershell")
        .args([
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            &format!("(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}').CommandLine"),
        ])
        .output()
        .ok()?;
    Some(String::from_utf8_lossy(&out.stdout).trim().to_string())
}

#[cfg(windows)]
fn port_listener_pids(port: u16) -> Vec<u32> {
    let out = match Command::new("netstat").args(["-ano", "-p", "tcp"]).output() {
        Ok(out) => out,
        Err(_) => return Vec::new(),
    };
    let mut pids = Vec::new();
    for line in String::from_utf8_lossy(&out.stdout).lines() {
        let fields: Vec<&str> = line.split_whitespace().collect();
        if fields.len() >= 5 && fields[3] == "LISTENING" && fields[1].ends_with(&format!(":{port}")) {
            if let Ok(pid) = fields[4].parse::<u32>() {
                pids.push(pid);
            }
        }
    }
    pids
}

#[cfg(windows)]
fn kill_stale_process(pid: u32) {
    let _ = Command::new("taskkill").args(["/PID", &pid.to_string(), "/T", "/F"]).output();
}

/// 启动前清理上一次会话残留的服务进程（扫描 8401..=8499 端口段）。
fn cleanup_stale_services(paths: &RuntimePaths, logs: &LogBuffer, sink: &LogSink) {
    cleanup_stale_services_in_range(paths, logs, sink, API_PORT_START..=API_PORT_START.saturating_add(PORT_SCAN_SPAN));
}

/// 清理残留服务进程的核心实现（端口范围可注入，便于测试）。
///
/// 应用崩溃或被强杀时，独立进程组里的服务进程会存活并占用端口（新会话被迫换端口）。
/// 两层策略：
/// 1. PID 文件：精确记录上次会话启动的进程，直接按 PID 清理。
/// 2. 端口扫描：PID 文件缺失（如运行时目录被删）时，按端口找监听进程兜底。
/// 只终止命令行包含 "mineru"（不区分大小写）的进程，避免误杀用户自己的进程。
fn cleanup_stale_services_in_range(
    paths: &RuntimePaths,
    logs: &LogBuffer,
    sink: &LogSink,
    port_range: std::ops::RangeInclusive<u16>,
) {
    let mut stale = StaleServices::default();
    match std::fs::read_to_string(pid_file_path(paths)) {
        Ok(text) => match serde_json::from_str::<StaleServices>(&text) {
            Ok(parsed) => stale = parsed,
            Err(e) => append_log(logs, sink, format!("[cleanup] invalid pid file: {e}")),
        },
        Err(_) => {}
    }

    let mut candidates: Vec<(u32, String)> = Vec::new();
    if let Some(pid) = stale.api_pid {
        candidates.push((pid, format!("api-server (port {:?})", stale.api_port)));
    }
    if let Some(pid) = stale.vlm_pid {
        candidates.push((pid, format!("vlm-server (port {:?})", stale.vlm_port)));
    }

    // 端口扫描兜底：找出每个被占用端口的监听进程。
    let mut occupied: Vec<u16> = Vec::new();
    for port in port_range {
        if TcpStream::connect(("127.0.0.1", port)).is_err() {
            continue;
        }
        occupied.push(port);
        for pid in port_listener_pids(port) {
            if !candidates.iter().any(|(candidate, _)| *candidate == pid) {
                candidates.push((pid, format!("listener on port {port}")));
            }
        }
    }

    for (pid, label) in &candidates {
        if !pid_alive(*pid) {
            continue;
        }
        let command = pid_command(*pid).unwrap_or_default();
        if !command.to_lowercase().contains("mineru") {
            append_log(logs, sink, format!("[cleanup] skip pid {pid} ({label}): not a mineru process: {command}"));
            continue;
        }
        append_log(logs, sink, format!("[cleanup] killing stale {label} pid {pid}"));
        kill_stale_process(*pid);
    }

    if !occupied.is_empty() {
        let deadline = Instant::now() + STALE_PORT_FREE_TIMEOUT;
        loop {
            let remaining: Vec<u16> = occupied
                .iter()
                .copied()
                .filter(|port| TcpStream::connect(("127.0.0.1", *port)).is_ok())
                .collect();
            if remaining.is_empty() || Instant::now() > deadline {
                if !remaining.is_empty() {
                    append_log(logs, sink, format!("[cleanup] ports still occupied after cleanup: {remaining:?}"));
                }
                break;
            }
            std::thread::sleep(Duration::from_millis(200));
        }
    }

    remove_pid_file(paths);
}

#[derive(Debug, Clone, Serialize)]
pub struct ServiceStatus {
    pub running: bool,
    pub healthy: bool,
    pub api_port: Option<u16>,
    pub vlm_port: Option<u16>,
    pub engine: String,
    pub version: Option<String>,
}

impl Default for ServiceStatus {
    fn default() -> Self {
        Self {
            running: false,
            healthy: false,
            api_port: None,
            vlm_port: None,
            engine: "unknown".into(),
            version: None,
        }
    }
}

pub struct ServiceManager {
    api_proc: Option<ManagedProc>,
    vlm_proc: Option<ManagedProc>,
    api_port: Option<u16>,
    vlm_port: Option<u16>,
    /// 服务日志尾部（供前端展示）。
    logs: LogBuffer,
    /// 持久化日志文件句柄（`<base>/logs/services.log`）。
    sink: LogSink,
}

impl Default for ServiceManager {
    fn default() -> Self {
        Self {
            api_proc: None,
            vlm_proc: None,
            api_port: None,
            vlm_port: None,
            logs: Arc::new(Mutex::new(Vec::new())),
            sink: Arc::new(Mutex::new(None)),
        }
    }
}

impl ServiceManager {
    pub fn new() -> Self {
        Self::default()
    }

    fn push_log(&mut self, line: String) {
        append_log(&self.logs, &self.sink, line);
    }

    pub fn logs(&self) -> Vec<String> {
        self.logs.lock().unwrap().clone()
    }

    /// 从起始端口向后扫描，返回第一个未被占用且不在排除列表中的端口。
    fn pick_port(start: u16, exclude: &[u16]) -> Option<u16> {
        for port in start..=start.saturating_add(PORT_SCAN_SPAN) {
            if exclude.contains(&port) {
                continue;
            }
            if TcpStream::connect(("127.0.0.1", port)).is_err() {
                return Some(port);
            }
        }
        None
    }

    /// 启动服务并等待 api-server 健康检查通过。
    pub fn start(&mut self, paths: &RuntimePaths, platform: &PlatformInfo) -> Result<ServiceStatus, String> {
        if self.api_proc.is_some() {
            return Err("services already running".into());
        }

        // 打开持久化日志文件（追加模式），本次启动的所有输出落盘。
        let log_dir = paths.base.join("logs");
        let _ = std::fs::create_dir_all(&log_dir);
        let file = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .open(log_dir.join("services.log"))
            .ok();
        *self.sink.lock().unwrap() = file;
        self.push_log(format!("[session] start attempt, cwd={}", paths.base.display()));

        // 清理上一次会话残留的服务进程（崩溃/强杀后独立进程组会存活并占用端口）。
        cleanup_stale_services(paths, &self.logs, &self.sink);

        let mut vlm_port: Option<u16> = None;
        let mut vlm_proc: Option<ManagedProc> = None;

        if platform.needs_standalone_vlm() {
            vlm_port = Some(Self::pick_port(VLM_PORT_START, &[]).ok_or_else(|| "no free port for vlm-server".to_string())?);
            let port = vlm_port.unwrap();
            self.push_log(format!("[start] vlm-server --engine {} on :{port}", platform.vlm_engine_flag()));
            vlm_proc = Some(spawn_service(
                &paths.mineru_kit,
                &[
                    "vlm-server",
                    "--engine",
                    platform.vlm_engine_flag(),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    &port.to_string(),
                ],
                &[("MINERU_MODEL_SOURCE", "modelscope")],
                &paths.base,
                &self.logs,
                &self.sink,
            )?);
        }

        // 排除 vlm 端口，避免 api-server 抢到 vlm-server 尚未完成绑定的端口。
        let exclude: Vec<u16> = vlm_port.iter().copied().collect();
        let api_port = Self::pick_port(API_PORT_START, &exclude).ok_or_else(|| "no free port for api-server".to_string())?;
        let mut args: Vec<String> = vec![
            "api-server".into(),
            "--host".into(),
            "127.0.0.1".into(),
            "--port".into(),
            api_port.to_string(),
            "--allow-local-source".into(),
        ];
        if let Some(port) = vlm_port {
            args.push("--vlm-server-url".into());
            args.push(format!("http://127.0.0.1:{port}/v1"));
        }
        let arg_refs: Vec<&str> = args.iter().map(String::as_str).collect();
        self.push_log(format!("[start] api-server on :{api_port}"));
        let api_proc =
            spawn_service(&paths.mineru_kit, &arg_refs, &[("MINERU_MODEL_SOURCE", "modelscope")], &paths.base, &self.logs, &self.sink)?;

        let api_pid = api_proc.child.id();
        let vlm_pid = vlm_proc.as_ref().map(|proc| proc.child.id());
        self.vlm_proc = vlm_proc;
        self.api_proc = Some(api_proc);
        self.vlm_port = vlm_port;
        self.api_port = Some(api_port);
        // 记录本会话进程 PID，下次启动时据此精确清理残留。
        write_pid_file(paths, api_pid, vlm_pid, api_port, vlm_port);

        match self.wait_healthy() {
            Ok(status) => Ok(status),
            Err(e) => {
                self.stop(paths);
                Err(e)
            }
        }
    }

    /// 轮询 /v1/health 直到 200 或超时。
    fn wait_healthy(&mut self) -> Result<ServiceStatus, String> {
        let port = self.api_port.expect("api_port set before wait_healthy");
        let deadline = Instant::now() + HEALTH_TIMEOUT;
        let client = reqwest::blocking::Client::builder()
            .timeout(Duration::from_secs(5))
            .build()
            .map_err(|e| e.to_string())?;
        loop {
            let alive = self.api_proc.as_mut().is_some_and(|p| p.is_alive());
            if !alive {
                // 等待进程退出且输出读取线程收尾，确保日志完整后再上报。
                if let Some(proc) = self.api_proc.as_mut() {
                    proc.wait_drained();
                }
                return Err(format!(
                    "api-server exited before becoming healthy; logs:\n{}",
                    self.logs.lock().unwrap().join("\n")
                ));
            }
            match client.get(format!("http://127.0.0.1:{port}/v1/health")).send() {
                Ok(resp) if resp.status().is_success() => {
                    let version = resp
                        .json::<serde_json::Value>()
                        .ok()
                        .and_then(|v| v.get("version").and_then(|s| s.as_str()).map(str::to_string));
                    return Ok(ServiceStatus {
                        running: true,
                        healthy: true,
                        api_port: Some(port),
                        vlm_port: self.vlm_port,
                        engine: self.engine_name(),
                        version,
                    });
                }
                _ => {}
            }
            if Instant::now() > deadline {
                return Err(format!(
                    "api-server did not become healthy within {}s",
                    HEALTH_TIMEOUT.as_secs()
                ));
            }
            std::thread::sleep(Duration::from_millis(1000));
        }
    }

    fn engine_name(&self) -> String {
        match self.vlm_port {
            Some(_) => "standalone".into(),
            None => "inline-llama-cpp".into(),
        }
    }

    pub fn stop(&mut self, paths: &RuntimePaths) {
        for option in [&mut self.vlm_proc, &mut self.api_proc] {
            if let Some(proc) = option.as_mut() {
                kill_service(proc);
            }
        }
        self.vlm_proc = None;
        self.api_proc = None;
        self.vlm_port = None;
        self.api_port = None;
        remove_pid_file(paths);
        self.push_log("[stop] all services stopped".into());
    }

    pub fn status(&mut self, platform: &PlatformInfo) -> ServiceStatus {
        let running = self.api_proc.as_mut().is_some_and(|p| p.is_alive());
        let mut status = ServiceStatus {
            running,
            healthy: false,
            api_port: self.api_port,
            vlm_port: self.vlm_port,
            engine: if platform.needs_standalone_vlm() {
                platform.vlm_engine_flag().into()
            } else {
                "inline-llama-cpp".into()
            },
            version: None,
        };
        if running {
            if let Some(port) = self.api_port {
                if let Ok(client) = reqwest::blocking::Client::builder()
                    .timeout(Duration::from_secs(3))
                    .build()
                {
                    if let Ok(resp) = client.get(format!("http://127.0.0.1:{port}/v1/health")).send() {
                        if resp.status().is_success() {
                            status.healthy = true;
                            if let Ok(v) = resp.json::<serde_json::Value>() {
                                status.version = v.get("version").and_then(|s| s.as_str()).map(str::to_string);
                            }
                        }
                    }
                }
            }
        }
        status
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// 复现桌面端监管启动（需要本机运行时已准备完成）。
    ///
    /// 在 GUI 类似环境（cwd=/、最小 PATH）下运行测试二进制可复现
    /// Dock 启动场景：`cd / && env -i HOME=$HOME PATH=/usr/bin:/bin <test-binary> --ignored --nocapture`
    #[test]
    #[ignore]
    fn start_services_repro() {
        let paths = RuntimePaths::new(None);
        let platform = PlatformInfo::detect();
        let mut mgr = ServiceManager::new();
        let result = mgr.start(&paths, &platform);
        eprintln!("RESULT: {result:?}");
        mgr.stop(&paths);
        assert!(result.is_ok(), "start failed: {:?}", result.err());
    }

    /// 验证残留清理：mineru 进程被终止、非 mineru 进程被跳过、端口释放、PID 文件删除。
    ///
    /// 使用 8490..=8499 端口段与临时目录，避免影响真实运行时与正在运行的服务。
    #[test]
    #[ignore]
    fn cleanup_stale_services_kills_mineru_only() {
        let base = std::env::temp_dir().join(format!("mineru-cleanup-test-{}", std::process::id()));
        std::fs::create_dir_all(&base).unwrap();
        let paths = RuntimePaths {
            base: base.clone(),
            bin: base.join("bin"),
            uv: base.join("bin").join("uv"),
            venv: base.join("runtime").join("venv"),
            python: base.join("runtime").join("venv").join("bin").join("python"),
            mineru_kit: base.join("runtime").join("venv").join("bin").join("mineru-kit"),
            wheels: base.join("bin").join("wheels"),
            repo_root: None,
        };
        let logs: LogBuffer = Arc::new(Mutex::new(Vec::new()));
        let sink: LogSink = Arc::new(Mutex::new(None));

        // 1) 命令行含 "mineru" 的假进程（PID 文件路径），应被终止。
        let dummy_script = base.join("mineru_dummy.py");
        std::fs::write(&dummy_script, "import time\ntime.sleep(300)\n").unwrap();
        let mut dummy = Command::new("python3").arg(&dummy_script).spawn().unwrap();
        let dummy_pid = dummy.id();

        // 2) 非 mineru 进程（PID 文件路径），必须被跳过。
        let mut other = Command::new("sleep").arg("300").spawn().unwrap();
        let other_pid = other.id();

        // 3) 命令行含 "mineru" 的端口监听进程（端口扫描兜底路径），应被终止且端口释放。
        let listener_script = base.join("mineru_dummy_server.py");
        std::fs::write(
            &listener_script,
            "import socket, time\ns = socket.socket()\ns.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\ns.bind(('127.0.0.1', 8495))\ns.listen()\ntime.sleep(300)\n",
        )
        .unwrap();
        let mut listener = Command::new("python3").arg(&listener_script).spawn().unwrap();
        let listener_pid = listener.id();
        let deadline = Instant::now() + Duration::from_secs(10);
        while Instant::now() < deadline && TcpStream::connect(("127.0.0.1", 8495)).is_err() {
            std::thread::sleep(Duration::from_millis(100));
        }
        assert!(TcpStream::connect(("127.0.0.1", 8495)).is_ok(), "dummy listener did not start");

        // 写入 PID 文件，模拟上一次会话的残留记录。
        write_pid_file(&paths, dummy_pid, Some(other_pid), 8491, Some(8492));
        assert!(pid_file_path(&paths).exists());

        cleanup_stale_services_in_range(&paths, &logs, &sink, 8490..=8499);

        // 收割子进程（僵尸进程对 kill(pid, 0) 仍返回成功）。
        let _ = dummy.try_wait();
        let _ = listener.try_wait();
        assert!(!pid_alive(dummy_pid), "stale mineru process should be killed");
        assert!(pid_alive(other_pid), "non-mineru process must not be killed");
        assert!(!pid_alive(listener_pid), "stale mineru listener should be killed");
        assert!(TcpStream::connect(("127.0.0.1", 8495)).is_err(), "port should be free");
        assert!(!pid_file_path(&paths).exists(), "pid file should be removed");

        // 收尾：清理存活的假进程与临时目录。
        let _ = other.kill();
        let _ = dummy.wait();
        let _ = other.wait();
        let _ = listener.wait();
        let _ = std::fs::remove_dir_all(&base);
    }
}

