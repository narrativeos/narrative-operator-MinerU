//! Tauri 命令与共享状态。
//!
//! 前端只通过这些命令与 Rust 后端交互；所有 Python 侧操作都经由
//! `mineru-kit` 公开 CLI 或 V1 HTTP API 完成。

use std::sync::Mutex;

use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager, State};
use tauri_plugin_dialog::DialogExt;

use crate::platform::PlatformInfo;
use crate::runtime::{self, ConnectionConfig, ConnectionMode, RuntimePaths, SetupProgress, TranslateConfig};
use crate::services::{ServiceManager, ServiceStatus};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum SetupPhase {
    /// 尚未开始。
    Idle,
    /// 首次启动流程进行中。
    Running,
    /// 运行时已就绪。
    Ready,
    /// 流程失败（error 字段有详情）。
    Failed,
}

#[derive(Debug, Clone, Serialize)]
pub struct SetupState {
    pub phase: SetupPhase,
    pub step: String,
    pub detail: String,
    pub error: Option<String>,
}

impl Default for SetupState {
    fn default() -> Self {
        Self { phase: SetupPhase::Idle, step: String::new(), detail: String::new(), error: None }
    }
}

pub struct AppState {
    pub platform: PlatformInfo,
    pub paths: RuntimePaths,
    pub setup: Mutex<SetupState>,
    pub services: Mutex<ServiceManager>,
    pub connection: Mutex<ConnectionConfig>,
}

impl AppState {
    pub fn new(resource_dir: Option<std::path::PathBuf>) -> Self {
        let platform = PlatformInfo::detect();
        let paths = RuntimePaths::new(resource_dir.as_deref());
        let mut setup = SetupState::default();
        if paths.is_setup_complete() {
            setup.phase = SetupPhase::Ready;
            setup.step = "done".into();
            setup.detail = "runtime ready".into();
        }
        let connection = ConnectionConfig::load(&paths);
        Self {
            platform,
            paths,
            setup: Mutex::new(setup),
            services: Mutex::new(ServiceManager::new()),
            connection: Mutex::new(connection),
        }
    }
}

fn emit_progress(app: &AppHandle, progress: &SetupProgress) {
    let _ = app.emit("setup-progress", progress);
}

#[tauri::command]
pub fn setup_status(state: State<AppState>) -> SetupState {
    state.setup.lock().unwrap().clone()
}

#[tauri::command]
pub fn platform_info(state: State<AppState>) -> PlatformInfo {
    state.platform.clone()
}

/// 读取 API 连接配置（managed / external）。
#[tauri::command]
pub fn get_connection(state: State<AppState>) -> ConnectionConfig {
    state.connection.lock().unwrap().clone()
}

/// 更新 API 连接配置并持久化。
///
/// - `mode = "managed"`：桌面端监管启动本地 api-server；`external_url` 被忽略。
/// - `mode = "external"`：连接用户自行启动的 API，`external_url` 必填。
#[tauri::command]
pub fn set_connection(state: State<'_, AppState>, mode: String, external_url: Option<String>) -> Result<ConnectionConfig, String> {
    let mode = match mode.as_str() {
        "managed" => ConnectionMode::Managed,
        "external" => ConnectionMode::External,
        other => return Err(format!("unknown connection mode: {other}")),
    };
    let external_url = match mode {
        ConnectionMode::Managed => None,
        ConnectionMode::External => Some(
            ConnectionConfig::normalize_external_url(external_url.as_deref().unwrap_or(""))
                .map_err(|e| format!("invalid external_url: {e}"))?,
        ),
    };
    let config = ConnectionConfig { mode, external_url };
    config.save(&state.paths).map_err(|e| format!("failed to save connection config: {e}"))?;
    *state.connection.lock().unwrap() = config.clone();
    Ok(config)
}

/// 读取翻译服务配置（api_key / base_url / model）。
#[tauri::command]
pub fn get_translate_config() -> TranslateConfig {
    TranslateConfig::load()
}

/// 更新翻译服务配置并持久化到 `~/.mineru/config.yaml`。
#[tauri::command]
pub fn set_translate_config(api_key: String, base_url: String, model: String, max_concurrency: u32) -> Result<TranslateConfig, String> {
    let config = TranslateConfig { api_key, base_url, model, max_concurrency: max_concurrency.clamp(1, 64) };
    config.save().map_err(|e| format!("failed to save translate config: {e}"))?;
    Ok(config)
}

/// 执行首次启动流程（uv → venv → mineru → 模型）。
#[tauri::command]
pub async fn run_setup(app: AppHandle, state: State<'_, AppState>) -> Result<(), String> {
    {
        let mut setup = state.setup.lock().unwrap();
        if setup.phase == SetupPhase::Running {
            return Err("setup already in progress".into());
        }
        setup.phase = SetupPhase::Running;
        setup.step = "uv".into();
        setup.detail = "checking uv...".into();
        setup.error = None;
    }

    let paths = state.paths.clone();
    let platform = state.platform.clone();

    tauri::async_runtime::spawn_blocking(move || {
        let report = |step: &str, detail: String| {
            let progress = SetupProgress { step: step.into(), detail, done: false, error: None };
            emit_progress(&app, &progress);
            let state = app.state::<AppState>();
            let mut setup = state.setup.lock().unwrap();
            setup.step = progress.step.clone();
            setup.detail = progress.detail.clone();
        };

        let result = (|| -> Result<(), String> {
            report("uv", "checking uv...".into());
            let uv = runtime::ensure_uv(&paths, &|d| report("uv", d))?;
            runtime::run_setup(&uv, &paths, &platform, &|p| {
                let state = app.state::<AppState>();
                let mut setup = state.setup.lock().unwrap();
                setup.step = p.step.clone();
                setup.detail = p.detail.clone();
                emit_progress(&app, &p);
            })
        })();

        let state = app.state::<AppState>();
        let mut setup = state.setup.lock().unwrap();
        if result.is_err() {
            setup.phase = SetupPhase::Failed;
            setup.error = result.as_ref().err().cloned();
        } else {
            setup.phase = SetupPhase::Ready;
            setup.step = "done".into();
            setup.detail = "runtime ready".into();
        }
        let progress = SetupProgress {
            step: setup.step.clone(),
            detail: setup.detail.clone(),
            done: true,
            error: setup.error.clone(),
        };
        emit_progress(&app, &progress);
        result
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
pub fn service_status(state: State<AppState>) -> ServiceStatus {
    state.services.lock().unwrap().status(&state.platform)
}

#[tauri::command]
pub fn service_logs(state: State<AppState>) -> Vec<String> {
    state.services.lock().unwrap().logs()
}

#[tauri::command]
pub fn start_services(state: State<'_, AppState>) -> Result<ServiceStatus, String> {
    let mut services = state.services.lock().unwrap();
    if services.status(&state.platform).running {
        return Ok(services.status(&state.platform));
    }
    services.start(&state.paths, &state.platform)
}

#[tauri::command]
pub fn stop_services(state: State<'_, AppState>) -> Result<(), String> {
    state.services.lock().unwrap().stop(&state.paths);
    Ok(())
}

/// 打开文件选择对话框，返回选中的本地文件路径。
#[tauri::command]
pub async fn pick_files(app: AppHandle) -> Result<Vec<String>, String> {
    let (tx, rx) = std::sync::mpsc::channel();
    app.dialog()
        .file()
        .add_filter(
            "Documents",
            &[
                "pdf", "docx", "pptx", "xlsx", "epub", "html", "htm", "csv", "tsv", "rtf", "ofd",
                "png", "jpg", "jpeg", "tiff", "webp",
            ],
        )
        .pick_files(move |paths| {
            let _ = tx.send(paths);
        });
    let paths = tauri::async_runtime::spawn_blocking(move || rx.recv())
        .await
        .map_err(|e| e.to_string())?
        .map_err(|e| e.to_string())?;
    Ok(match paths {
        Some(selected) => selected
            .into_iter()
            .filter_map(|p| p.into_path().ok().map(|path| path.to_string_lossy().to_string()))
            .collect(),
        None => Vec::new(),
    })
}

/// 保存产物字节到用户选择的位置，返回最终路径。
#[tauri::command]
pub async fn save_artifact(app: AppHandle, filename: String, bytes: Vec<u8>) -> Result<String, String> {
    let (tx, rx) = std::sync::mpsc::channel();
    app.dialog()
        .file()
        .set_file_name(&filename)
        .save_file(move |path| {
            let _ = tx.send(path);
        });
    let path = tauri::async_runtime::spawn_blocking(move || rx.recv())
        .await
        .map_err(|e| e.to_string())?
        .map_err(|e| e.to_string())?
        .ok_or_else(|| "save canceled".to_string())?
        .into_path()
        .map_err(|e| format!("invalid save path: {e:?}"))?;
    std::fs::write(&path, &bytes).map_err(|e| format!("failed to write file: {e}"))?;
    Ok(path.to_string_lossy().to_string())
}

/// 在系统文件管理器中打开路径。
#[tauri::command]
pub fn open_path(path: String) -> Result<(), String> {
    let program = if cfg!(windows) { "explorer" } else if cfg!(target_os = "macos") { "open" } else { "xdg-open" };
    std::process::Command::new(program).arg(&path).spawn().map_err(|e| format!("failed to open: {e}"))?;
    Ok(())
}
