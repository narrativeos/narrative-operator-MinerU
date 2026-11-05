//! 平台事实与部署映射。
//!
//! 遵循项目"确定性优先"原则：平台 → VLM 引擎 / pip extra 的映射全部显式声明，
//! 不使用运行时注册或动态探测回退链。

use std::process::Command;
use std::sync::mpsc;
use std::thread;
use std::time::Duration;

#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Os {
    Windows,
    Macos,
    Linux,
    Other,
}

/// 桌面端为该平台选择的 VLM 运行形态。
#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize)]
#[serde(rename_all = "kebab-case")]
pub enum VlmPlan {
    /// 独立 vlm-server 进程（lmdeploy，NVIDIA）。
    Lmdeploy,
    /// 独立 vlm-server 进程（vllm，Linux NVIDIA）。
    Vllm,
    /// 独立 vlm-server 进程（mlx，Apple Silicon）。
    Mlx,
    /// llama.cpp 内联运行在 api-server 进程内（Vulkan/CPU），无独立 VLM 服务。
    InlineLlamaCpp,
}

#[derive(Debug, Clone, serde::Serialize)]
pub struct PlatformInfo {
    pub os: Os,
    pub arch: String,
    pub has_nvidia: bool,
    /// 该平台确定的 VLM 运行形态（显式映射的结果）。
    pub vlm_plan: VlmPlan,
}

impl PlatformInfo {
    pub fn detect() -> Self {
        let os = if cfg!(windows) {
            Os::Windows
        } else if cfg!(target_os = "macos") {
            Os::Macos
        } else if cfg!(target_os = "linux") {
            Os::Linux
        } else {
            Os::Other
        };
        let arch = std::env::consts::ARCH.to_string();
        let has_nvidia = Self::probe_nvidia();
        let vlm_plan = Self::plan_for(os, &arch, has_nvidia);
        Self { os, arch, has_nvidia, vlm_plan }
    }

    fn plan_for(os: Os, arch: &str, has_nvidia: bool) -> VlmPlan {
        match (os, has_nvidia) {
            (Os::Windows, true) => VlmPlan::Lmdeploy,
            (Os::Windows, false) => VlmPlan::InlineLlamaCpp,
            (Os::Macos, _) if arch == "aarch64" => VlmPlan::Mlx,
            (Os::Macos, _) => VlmPlan::InlineLlamaCpp,
            (Os::Linux, true) => VlmPlan::Vllm,
            (Os::Linux, false) => VlmPlan::InlineLlamaCpp,
            (Os::Other, _) => VlmPlan::InlineLlamaCpp,
        }
    }

    /// best-effort 探测 NVIDIA GPU：nvidia-smi 存在且 5 秒内成功返回。
    fn probe_nvidia() -> bool {
        let (tx, rx) = mpsc::channel();
        let handle = thread::spawn(move || {
            let result = Command::new("nvidia-smi").arg("--version").output();
            let _ = tx.send(result.map(|output| output.status.success()));
        });
        match rx.recv_timeout(Duration::from_secs(5)) {
            Ok(Ok(ok)) => ok,
            _ => {
                let _ = handle.join();
                false
            }
        }
    }

    /// 显式平台 → VLM 引擎映射（detect 时已计算并缓存）：
    ///
    /// - Windows + NVIDIA → lmdeploy（独立 vlm-server）
    /// - Windows 无 NVIDIA → llama.cpp 内联
    /// - macOS arm64 → mlx（独立 vlm-server）
    /// - macOS intel → llama.cpp 内联
    /// - Linux + NVIDIA → vllm（独立 vlm-server）
    /// - Linux 无 NVIDIA → llama.cpp 内联
    pub fn vlm_plan(&self) -> VlmPlan {
        self.vlm_plan
    }

    /// 需要安装的 pip extra（空串表示基础包）。
    ///
    /// `mineru[full]` 通过环境标记按平台分发引擎依赖：
    /// Linux → vllm，Windows → lmdeploy（见 pyproject.toml）。
    pub fn pip_extra(&self) -> &'static str {
        match self.vlm_plan {
            VlmPlan::Lmdeploy | VlmPlan::Vllm => "full",
            VlmPlan::Mlx | VlmPlan::InlineLlamaCpp => "",
        }
    }

    /// 基础包之外需要追加安装的包（与仓库根目录 `setup.sh` / `mineru[full]` 的平台标记保持一致）。
    pub fn extra_packages(&self) -> Vec<&'static str> {
        match self.vlm_plan {
            VlmPlan::Mlx => vec!["mlx-vlm==0.7.1"],
            _ => Vec::new(),
        }
    }

    /// 是否需要独立 vlm-server 进程。
    pub fn needs_standalone_vlm(&self) -> bool {
        matches!(self.vlm_plan(), VlmPlan::Lmdeploy | VlmPlan::Vllm | VlmPlan::Mlx)
    }

    /// vlm-server 的 `--engine` 取值（仅独立形态使用）。
    pub fn vlm_engine_flag(&self) -> &'static str {
        match self.vlm_plan() {
            VlmPlan::Lmdeploy => "lmdeploy",
            VlmPlan::Vllm => "vllm",
            VlmPlan::Mlx => "mlx",
            VlmPlan::InlineLlamaCpp => "llama-cpp",
        }
    }
}
