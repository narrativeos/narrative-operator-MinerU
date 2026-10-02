//! 本地 Python 运行时引导：uv → venv → mineru → 模型。
//!
//! 分发策略（确定性）：
//! - uv 固定版本 0.7.16，优先使用 PATH 中的 uv，否则下载固定版本并校验 SHA256。
//! - Python 固定 3.12（由 uv 管理下载）。
//! - mineru 从安装包内置 wheelhouse 安装（`--find-links`），docvortex 依赖
//!   由同一 wheelhouse 中的本地 wheel 满足；开发模式下 wheelhouse 缺失时
//!   回退到仓库根目录的 `uv pip install -e .`。

use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde::{Deserialize, Serialize};

use crate::platform::PlatformInfo;

/// 固定 uv 版本与发行物 SHA256（astral-sh/uv releases）。
pub const UV_VERSION: &str = "0.7.16";
const UV_SHA256_WINDOWS_X86_64: &str = "409d19c14a9b1ce83bf7331dbda89984802efb3a2fbf9ffdf149b22ab9cf2826";
const UV_SHA256_MACOS_AARCH64: &str = "a157919a2a615fac5de0fcef5120a63de7e6582fb6e0ae4428238af347ed1054";
const UV_SHA256_MACOS_X86_64: &str = "414cb3c348b0482bc88fdabbc267973a11401e684a78fd471b2c4553fa8b6965";
const UV_SHA256_LINUX_X86_64: &str = "c51f5dc9fd33e789992839d2957d6cfe0b6dce1cd7ec641740af456b12e9d468";
const UV_SHA256_LINUX_AARCH64: &str = "4ff5b8542514b453073cad1dfba08db751ada21981b869c69a2ac29fd639b586";

const PYTHON_VERSION: &str = "3.12";
const SETUP_MARKER: &str = "setup-complete.json";

#[derive(Debug, Clone, Serialize)]
pub struct RuntimePaths {
    /// 运行时根目录：Windows %LOCALAPPDATA%\MinerU，macOS ~/Library/Application Support/MinerU，Linux ~/.local/share/mineru-desktop。
    pub base: PathBuf,
    pub bin: PathBuf,
    pub uv: PathBuf,
    pub venv: PathBuf,
    pub python: PathBuf,
    pub mineru_kit: PathBuf,
    /// 安装包内置 wheelhouse（Tauri resource 目录下的 wheels/）。
    pub wheels: PathBuf,
    /// 开发模式下的仓库根目录（wheelhouse 缺失时回退）。
    pub repo_root: Option<PathBuf>,
}

impl RuntimePaths {
    pub fn new(resource_dir: Option<&Path>) -> Self {
        let base = dirs::data_dir()
            .unwrap_or_else(|| PathBuf::from("."))
            .join(if cfg!(windows) { "MinerU" } else if cfg!(target_os = "macos") { "MinerU" } else { "mineru-desktop" });
        let bin = base.join("bin");
        let venv = base.join("runtime").join("venv");
        let (python, mineru_kit) = if cfg!(windows) {
            (venv.join("Scripts").join("python.exe"), venv.join("Scripts").join("mineru-kit.exe"))
        } else {
            (venv.join("bin").join("python"), venv.join("bin").join("mineru-kit"))
        };
        let uv = bin.join(if cfg!(windows) { "uv.exe" } else { "uv" });
        // 发布模式：resource_dir/wheels；开发模式：resource_dir 指向 src-tauri/，
        // 资源实际位于 src-tauri/resources/wheels。
        let wheels = resource_dir
            .map(|dir| {
                let direct = dir.join("wheels");
                if direct.is_dir() {
                    direct
                } else {
                    dir.join("resources").join("wheels")
                }
            })
            .unwrap_or_else(|| bin.join("wheels"));
        let repo_root = if cfg!(debug_assertions) {
            // 开发模式：desktop/src-tauri 的上两级即仓库根目录。
            let candidate = Path::new(env!("CARGO_MANIFEST_DIR")).join("..").join("..");
            candidate.canonicalize().ok()
        } else {
            None
        };
        Self { base, bin, uv, venv, python, mineru_kit, wheels, repo_root }
    }

    pub fn setup_marker(&self) -> PathBuf {
        self.base.join(SETUP_MARKER)
    }

    pub fn is_setup_complete(&self) -> bool {
        self.setup_marker().exists()
    }

    pub fn mark_setup_complete(&self, info: &serde_json::Value) -> std::io::Result<()> {
        fs::create_dir_all(&self.base)?;
        fs::write(self.setup_marker(), serde_json::to_string_pretty(info).unwrap_or_default())
    }

    pub fn connection_file(&self) -> PathBuf {
        self.base.join("connection.json")
    }
}

/// API 连接模式：
/// - `managed`：由桌面端监管启动本地 api-server（默认）。
/// - `external`：连接用户自行启动的 API（CLI/脚本/远程），桌面端不启动任何进程。
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ConnectionMode {
    Managed,
    External,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ConnectionConfig {
    pub mode: ConnectionMode,
    /// external 模式下的 API 基地址（如 `http://127.0.0.1:8401`，无尾部斜杠）。
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub external_url: Option<String>,
}

impl Default for ConnectionConfig {
    fn default() -> Self {
        Self { mode: ConnectionMode::Managed, external_url: None }
    }
}

impl ConnectionConfig {
    /// 从 `<base>/connection.json` 读取；文件缺失或损坏时回退默认（managed）。
    pub fn load(paths: &RuntimePaths) -> Self {
        fs::read_to_string(paths.connection_file())
            .ok()
            .and_then(|text| serde_json::from_str(&text).ok())
            .unwrap_or_default()
    }

    pub fn save(&self, paths: &RuntimePaths) -> Result<(), String> {
        fs::create_dir_all(&paths.base).map_err(|e| e.to_string())?;
        let text = serde_json::to_string_pretty(self).map_err(|e| e.to_string())?;
        fs::write(paths.connection_file(), text).map_err(|e| e.to_string())
    }

    /// 校验并规范化 external URL（必须 http/https，去尾部斜杠）。
    pub fn normalize_external_url(raw: &str) -> Result<String, String> {
        let trimmed = raw.trim();
        if !trimmed.starts_with("http://") && !trimmed.starts_with("https://") {
            return Err("external API URL must start with http:// or https://".into());
        }
        Ok(trimmed.trim_end_matches('/').to_string())
    }
}

// ── 翻译配置 ──────────────────────────────────────────────────────────────────

/// 翻译服务连接参数，持久化到 `~/.mineru/config.yaml` 的 `translate` 段。
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TranslateConfig {
    #[serde(default)]
    pub api_key: String,
    #[serde(default = "default_translate_base_url")]
    pub base_url: String,
    #[serde(default = "default_translate_model")]
    pub model: String,
    #[serde(default = "default_translate_max_concurrency")]
    pub max_concurrency: u32,
}

fn default_translate_base_url() -> String {
    "http://127.0.0.1:1234/v1".into()
}

fn default_translate_model() -> String {
    "google/gemma-4-26b-a4b-qat".into()
}

fn default_translate_max_concurrency() -> u32 {
    4
}

impl Default for TranslateConfig {
    fn default() -> Self {
        Self { api_key: String::new(), base_url: default_translate_base_url(), model: default_translate_model(), max_concurrency: default_translate_max_concurrency() }
    }
}

impl TranslateConfig {
    /// 返回 `~/.mineru/config.yaml` 路径（与 Python 侧 `_mineru_home()` 一致）。
    fn config_file() -> PathBuf {
        let home = std::env::var("MINERU_HOME")
            .ok()
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
            .or_else(|| dirs::home_dir().map(|h| h.join(".mineru")))
            .unwrap_or_else(|| PathBuf::from(".mineru"));
        home.join("config.yaml")
    }

    /// 从 `~/.mineru/config.yaml` 读取 `translate` 段；文件缺失或无该段时返回默认值。
    pub fn load() -> Self {
        let path = Self::config_file();
        let text = match fs::read_to_string(&path) {
            Ok(t) => t,
            Err(_) => return Self::default(),
        };
        let doc: serde_yaml::Value = match serde_yaml::from_str(&text) {
            Ok(v) => v,
            Err(_) => return Self::default(),
        };
        let translate = match doc.get("translate") {
            Some(v) => v,
            None => return Self::default(),
        };
        let mut cfg = Self::default();
        if let Some(v) = translate.get("api_key").and_then(|v| v.as_str()) {
            cfg.api_key = v.to_string();
        }
        if let Some(v) = translate.get("base_url").and_then(|v| v.as_str()) {
            cfg.base_url = v.to_string();
        }
        if let Some(v) = translate.get("model").and_then(|v| v.as_str()) {
            cfg.model = v.to_string();
        }
        if let Some(v) = translate.get("max_concurrency").and_then(|v| v.as_u64()) {
            cfg.max_concurrency = v.clamp(1, 64) as u32;
        }
        cfg
    }

    /// 将 `translate` 段写入 `~/.mineru/config.yaml`，保留其他已有配置段。
    pub fn save(&self) -> Result<(), String> {
        let path = Self::config_file();
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        // 读取现有文档（保留其他段）。
        let mut doc: serde_yaml::Value = fs::read_to_string(&path)
            .ok()
            .and_then(|text| serde_yaml::from_str(&text).ok())
            .unwrap_or(serde_yaml::Value::Mapping(Default::default()));
        let mapping = doc.as_mapping_mut().ok_or("config.yaml root is not a mapping")?;
        let translate_map = serde_yaml::Mapping::from_iter([
            ("api_key".into(), serde_yaml::Value::String(self.api_key.clone())),
            ("base_url".into(), serde_yaml::Value::String(self.base_url.clone())),
            ("model".into(), serde_yaml::Value::String(self.model.clone())),
            ("max_concurrency".into(), serde_yaml::Value::Number(self.max_concurrency.into())),
        ]);
        mapping.insert("translate".into(), serde_yaml::Value::Mapping(translate_map));
        let text = serde_yaml::to_string(&doc).map_err(|e| e.to_string())?;
        fs::write(&path, text).map_err(|e| e.to_string())
    }
}

/// 首次启动向导的进度事件载荷。
#[derive(Debug, Clone, Serialize)]
pub struct SetupProgress {
    pub step: String,
    pub detail: String,
    pub done: bool,
    pub error: Option<String>,
}

/// 执行一次 uv 子命令，返回 (输出尾部, 退出码)。
fn run_uv(uv: &Path, args: &[&str], env: &[(&str, &str)], cwd: Option<&Path>) -> Result<(String, i32), String> {
    let mut command = Command::new(uv);
    command.args(args).envs(env.iter().copied());
    if let Some(dir) = cwd {
        command.current_dir(dir);
    }
    let output = command.output().map_err(|e| format!("failed to run uv: {e}"))?;
    let mut text = String::from_utf8_lossy(&output.stdout).to_string();
    let stderr = String::from_utf8_lossy(&output.stderr);
    if !stderr.trim().is_empty() {
        text.push_str(&stderr);
    }
    let tail: String = text.chars().rev().take(2000).collect::<Vec<_>>().into_iter().rev().collect();
    Ok((tail, output.status.code().unwrap_or(-1)))
}

fn which(name: &str) -> Option<PathBuf> {
    let path_var = std::env::var_os("PATH")?;
    std::env::split_paths(&path_var)
        .map(|dir| dir.join(name))
        .find(|candidate| candidate.is_file())
}

/// 查找 uv：先 PATH，再常见安装位置。
///
/// 从 Dock/Finder 启动的 GUI 应用 PATH 极简（仅 /usr/bin:/bin 等），
/// Homebrew（/opt/homebrew/bin）、~/.local/bin、~/.cargo/bin 中的 uv 不可见，
/// 需要显式探测这些位置，避免重复下载。
fn find_uv() -> Option<PathBuf> {
    const UV_BIN: &str = if cfg!(windows) { "uv.exe" } else { "uv" };
    if let Some(in_path) = which(UV_BIN) {
        return Some(in_path);
    }
    let home = dirs::home_dir()?;
    let mut candidates = vec![
        home.join(".local").join("bin").join(UV_BIN),
        home.join(".cargo").join("bin").join(UV_BIN),
    ];
    if cfg!(windows) {
        if let Ok(local) = std::env::var("LOCALAPPDATA") {
            candidates.push(PathBuf::from(local.clone()).join("uv").join(UV_BIN));
            candidates.push(PathBuf::from(local).join("Microsoft").join("WinGet").join("Links").join(UV_BIN));
        }
    } else {
        candidates.push(PathBuf::from("/opt/homebrew/bin").join(UV_BIN));
        candidates.push(PathBuf::from("/usr/local/bin").join(UV_BIN));
    }
    candidates.into_iter().find(|c| c.is_file())
}

/// 确保 uv 可用：内置路径 → PATH → 固定版本下载（SHA256 校验）。
pub fn ensure_uv(paths: &RuntimePaths, on_detail: &dyn Fn(String)) -> Result<PathBuf, String> {
    if paths.uv.exists() {
        return Ok(paths.uv.clone());
    }
    if let Some(in_path) = find_uv() {
        return Ok(in_path);
    }

    on_detail(format!("downloading uv {UV_VERSION}..."));
    fs::create_dir_all(&paths.bin).map_err(|e| e.to_string())?;
    let arch = std::env::consts::ARCH;
    let (artifact, sha256): (&str, &str) = if cfg!(windows) {
        ("uv-x86_64-pc-windows-msvc.zip", UV_SHA256_WINDOWS_X86_64)
    } else if cfg!(target_os = "macos") {
        if arch == "aarch64" {
            ("uv-aarch64-apple-darwin.tar.gz", UV_SHA256_MACOS_AARCH64)
        } else {
            ("uv-x86_64-apple-darwin.tar.gz", UV_SHA256_MACOS_X86_64)
        }
    } else if cfg!(target_os = "linux") {
        if arch == "aarch64" {
            ("uv-aarch64-unknown-linux-gnu.tar.gz", UV_SHA256_LINUX_AARCH64)
        } else {
            ("uv-x86_64-unknown-linux-gnu.tar.gz", UV_SHA256_LINUX_X86_64)
        }
    } else {
        return Err("no pinned uv artifact for this platform; install uv manually".into());
    };
    let url = format!("https://github.com/astral-sh/uv/releases/download/{UV_VERSION}/{artifact}");
    let is_zip = artifact.ends_with(".zip");

    let bytes = download(url.as_str(), on_detail)?;
    verify_sha256(&bytes, sha256)?;
    let tmp = paths.bin.join(if is_zip { "uv-download.zip" } else { "uv-download.tar.gz" });
    fs::write(&tmp, &bytes).map_err(|e| e.to_string())?;
    if is_zip {
        extract_zip(&tmp, &paths.bin, "uv.exe")?;
    } else {
        extract_tar_gz(&tmp, &paths.bin, "uv")?;
    }
    let _ = fs::remove_file(&tmp);
    if !paths.uv.exists() {
        return Err("uv extraction failed: binary not found".into());
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mut perm = fs::metadata(&paths.uv).map_err(|e| e.to_string())?.permissions();
        perm.set_mode(0o755);
        fs::set_permissions(&paths.uv, perm).map_err(|e| e.to_string())?;
    }
    Ok(paths.uv.clone())
}

struct CountingWriter<W: Write> {
    inner: W,
    total: usize,
    last_report: std::time::Instant,
    expected: u64,
}

impl<W: Write> Write for CountingWriter<W> {
    fn write(&mut self, buf: &[u8]) -> std::io::Result<usize> {
        let n = self.inner.write(buf)?;
        self.total += n;
        if self.last_report.elapsed().as_secs() >= 2 {
            self.last_report = std::time::Instant::now();
            let pct = if self.expected > 0 { self.total * 100 / self.expected as usize } else { 0 };
            eprintln!("[uv-download] {pct}% ({} KB)", self.total / 1024);
        }
        Ok(n)
    }
    fn flush(&mut self) -> std::io::Result<()> {
        self.inner.flush()
    }
}

fn download(url: &str, on_detail: &dyn Fn(String)) -> Result<Vec<u8>, String> {
    on_detail("downloading uv...".into());
    let client = reqwest::blocking::Client::builder()
        .timeout(std::time::Duration::from_secs(600))
        .build()
        .map_err(|e| e.to_string())?;
    let mut resp = client.get(url).send().map_err(|e| format!("download failed: {e}"))?;
    if !resp.status().is_success() {
        return Err(format!("download failed: HTTP {}", resp.status()));
    }
    let expected = resp.content_length().unwrap_or(0);
    let mut buf: Vec<u8> = Vec::new();
    {
        let mut writer = CountingWriter { inner: &mut buf, total: 0, last_report: std::time::Instant::now(), expected };
        resp.copy_to(&mut writer).map_err(|e| format!("download failed: {e}"))?;
    }
    Ok(buf)
}

fn verify_sha256(bytes: &[u8], expected: &str) -> Result<(), String> {
    use sha2::{Digest, Sha256};
    let mut hasher = Sha256::new();
    hasher.update(bytes);
    let hex = format!("{:x}", hasher.finalize());
    if hex != expected {
        return Err(format!("uv download checksum mismatch: got {hex}, expected {expected}"));
    }
    Ok(())
}

fn extract_zip(archive: &Path, dest: &Path, binary_name: &str) -> Result<(), String> {
    let file = fs::File::open(archive).map_err(|e| e.to_string())?;
    let mut archive = zip::ZipArchive::new(file).map_err(|e| format!("bad zip: {e}"))?;
    for i in 0..archive.len() {
        let mut entry = archive.by_index(i).map_err(|e: zip::result::ZipError| e.to_string())?;
        let name = entry.name().to_string();
        if !name.ends_with(binary_name) {
            continue;
        }
        let mut out = fs::File::create(dest.join(binary_name)).map_err(|e| e.to_string())?;
        std::io::copy(&mut entry, &mut out).map_err(|e| e.to_string())?;
        return Ok(());
    }
    Err(format!("binary {binary_name} not found in archive"))
}

fn extract_tar_gz(archive: &Path, dest: &Path, binary_name: &str) -> Result<(), String> {
    let file = fs::File::open(archive).map_err(|e| e.to_string())?;
    let gz = flate2::read::GzDecoder::new(file);
    let mut tar = tar::Archive::new(gz);
    for entry in tar.entries().map_err(|e| e.to_string())? {
        let mut entry = entry.map_err(|e: std::io::Error| e.to_string())?;
        let entry_path = entry.path().map_err(|e: std::io::Error| e.to_string())?;
        let name = entry_path.file_name().and_then(|p| p.to_str()).unwrap_or("");
        if name != binary_name {
            continue;
        }
        let mut out = fs::File::create(dest.join(binary_name)).map_err(|e| e.to_string())?;
        std::io::copy(&mut entry, &mut out).map_err(|e| e.to_string())?;
        return Ok(());
    }
    Err(format!("binary {binary_name} not found in archive"))
}

/// 确保 venv 存在（uv venv --python 3.12）。
pub fn ensure_venv(uv: &Path, paths: &RuntimePaths, on_detail: &dyn Fn(String)) -> Result<(), String> {
    if paths.python.exists() {
        return Ok(());
    }
    on_detail(format!("creating Python {PYTHON_VERSION} environment..."));
    let (tail, code) = run_uv(
        uv,
        &["venv", "--python", PYTHON_VERSION, paths.venv.to_str().unwrap_or("")],
        &[],
        None,
    )?;
    if code != 0 || !paths.python.exists() {
        return Err(format!("uv venv failed (exit {code}):\n{tail}"));
    }
    Ok(())
}

/// 确保 mineru 已安装：wheelhouse（发布模式）或仓库根目录（开发模式）。
pub fn ensure_project(uv: &Path, paths: &RuntimePaths, platform: &PlatformInfo, on_detail: &dyn Fn(String)) -> Result<(), String> {
    let check = Command::new(&paths.python)
        .arg("-c")
        .arg("import mineru")
        .output()
        .map_err(|e| format!("failed to run python: {e}"))?;
    if check.status.success() {
        return Ok(());
    }

    let extra = platform.pip_extra();
    let wheels_dir = &paths.wheels;
    if wheels_dir.is_dir() && wheels_dir.read_dir().map(|mut d| d.next().is_some()).unwrap_or(false) {
        // 发布模式：从内置 wheelhouse 安装（mineru wheel 的 docvortex 依赖由本地 wheel 满足，
        // extra 依赖如 vllm/lmdeploy/torch 从 PyPI 解析）。
        let mineru_wheel = find_wheel(wheels_dir, "mineru")
            .ok_or_else(|| "mineru wheel not found in bundled wheelhouse".to_string())?;
        let requirement = if extra.is_empty() {
            mineru_wheel.to_string_lossy().to_string()
        } else {
            format!("{}[{}]", mineru_wheel.to_string_lossy(), extra)
        };
        on_detail(format!("installing MinerU ({})... this may take a few minutes", if extra.is_empty() { "base" } else { extra }));
        let (tail, code) = run_uv(
            uv,
            &[
                "pip",
                "install",
                "--python",
                paths.python.to_str().unwrap_or(""),
                "--find-links",
                wheels_dir.to_str().unwrap_or(""),
                &requirement,
            ],
            &[],
            None,
        )?;
        if code != 0 {
            return Err(format!("uv pip install failed (exit {code}):\n{tail}"));
        }
    } else if let Some(root) = &paths.repo_root {
        // 开发模式：从仓库根目录可编辑安装。
        on_detail("installing MinerU from repository (dev mode)...".into());
        let requirement = if extra.is_empty() { ".".to_string() } else { format!(".[{}]", extra) };
        let (tail, code) = run_uv(
            uv,
            &["pip", "install", "--python", paths.python.to_str().unwrap_or(""), "-e", &requirement],
            &[],
            Some(root),
        )?;
        if code != 0 {
            return Err(format!("uv pip install -e failed (exit {code}):\n{tail}"));
        }
    } else {
        return Err("no bundled wheelhouse and no repository root (release build without wheels)".into());
    }

    // 平台追加包（如 macOS arm64 的 mlx-vlm）。
    let extra_packages = platform.extra_packages();
    if !extra_packages.is_empty() {
        on_detail(format!("installing {}...", extra_packages.join(", ")));
        let mut args: Vec<&str> = vec!["pip", "install", "--python", paths.python.to_str().unwrap_or("")];
        args.extend(extra_packages.iter().copied());
        let (tail, code) = run_uv(uv, &args, &[], None)?;
        if code != 0 {
            return Err(format!("uv pip install extra packages failed (exit {code}):\n{tail}"));
        }
    }

    let check = Command::new(&paths.python)
        .arg("-c")
        .arg("import mineru")
        .output()
        .map_err(|e| format!("failed to run python: {e}"))?;
    if !check.status.success() {
        return Err("mineru is still not importable after install".into());
    }
    Ok(())
}

fn find_wheel(dir: &Path, name: &str) -> Option<PathBuf> {
    let entries = fs::read_dir(dir).ok()?;
    for entry in entries.flatten() {
        let file_name = entry.file_name().to_string_lossy().to_string();
        if file_name.starts_with(&format!("{name}-")) && file_name.ends_with(".whl") {
            return Some(entry.path());
        }
    }
    None
}

/// 下载 standard 档位所需模型（幂等：已存在时跳过）。
pub fn ensure_models(paths: &RuntimePaths, on_detail: &dyn Fn(String)) -> Result<(), String> {
    on_detail("downloading models (VLM ~2.15 GB, may take a while)...".into());
    let output = Command::new(&paths.mineru_kit)
        .args(["models", "download", "--tier", "standard"])
        .env("MINERU_MODEL_SOURCE", "modelscope")
        .output()
        .map_err(|e| format!("failed to run mineru-kit models download: {e}"))?;
    let mut text = String::from_utf8_lossy(&output.stdout).to_string();
    let stderr = String::from_utf8_lossy(&output.stderr);
    if !stderr.trim().is_empty() {
        text.push_str(&stderr);
    }
    if !output.status.success() {
        let tail: String = text.chars().rev().take(2000).collect::<Vec<_>>().into_iter().rev().collect();
        return Err(format!("model download failed (exit {:?}):\n{tail}", output.status.code()));
    }
    Ok(())
}

/// 完整首次启动流程：uv → venv → mineru → 模型。
pub fn run_setup(
    uv: &Path,
    paths: &RuntimePaths,
    platform: &PlatformInfo,
    on_progress: &dyn Fn(SetupProgress),
) -> Result<(), String> {
    let report = |step: &str, detail: String| {
        on_progress(SetupProgress { step: step.into(), detail, done: false, error: None });
    };

    report("venv", "checking Python environment...".into());
    ensure_venv(uv, paths, &|d| report("venv", d))?;

    report("project", "checking MinerU installation...".into());
    ensure_project(uv, paths, platform, &|d| report("project", d))?;

    report("models", "checking models...".into());
    ensure_models(paths, &|d| report("models", d))?;

    paths
        .mark_setup_complete(&serde_json::json!({
            "uv_version": UV_VERSION,
            "python": PYTHON_VERSION,
            "platform": platform.os,
            "vlm_plan": platform.vlm_plan(),
        }))
        .map_err(|e| e.to_string())?;
    Ok(())
}

