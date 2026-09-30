import type { PlatformInfo, SetupState } from "../lib/tauri";

interface Props {
  setup: SetupState;
  platform: PlatformInfo | null;
  onRunSetup: () => void;
}

const STEPS: { id: string; label: string }[] = [
  { id: "uv", label: "uv 运行时" },
  { id: "venv", label: "Python 环境" },
  { id: "project", label: "MinerU 安装" },
  { id: "models", label: "模型下载" },
];

export default function SetupWizard({ setup, platform, onRunSetup }: Props) {
  const running = setup.phase === "running";
  const failed = setup.phase === "failed";

  const stepIndex = STEPS.findIndex((s) => s.id === setup.step);
  const ENGINE_LABELS: Record<PlatformInfo["vlm_plan"], string> = {
    lmdeploy: "NVIDIA GPU · lmdeploy",
    vllm: "NVIDIA GPU · vllm",
    mlx: "Apple Silicon · mlx",
    "inline-llama-cpp": "CPU · llama.cpp（Vulkan）",
  };
  const engineLabel = platform ? ENGINE_LABELS[platform.vlm_plan] : "检测中...";

  return (
    <div className="setup">
      <div className="setup-card">
        <h1>MinerU Desktop</h1>
        <p className="setup-sub">本地文档解析 · 首次启动准备</p>

        <div className="setup-engine">
          推理引擎：<strong>{engineLabel}</strong>
        </div>

        <ul className="setup-steps">
          {STEPS.map((step, i) => {
            const state = failed
              ? i <= stepIndex
                ? "error"
                : "pending"
              : running
                ? i < stepIndex
                  ? "done"
                  : i === stepIndex
                    ? "active"
                    : "pending"
                : "pending";
            return (
              <li key={step.id} className={`setup-step ${state}`}>
                <span className="step-dot" />
                <span className="step-label">{step.label}</span>
                {state === "active" && <span className="step-detail">{setup.detail}</span>}
              </li>
            );
          })}
        </ul>

        {failed && (
          <div className="setup-error">
            <pre>{setup.error ?? "unknown error"}</pre>
          </div>
        )}

        <button className="btn primary" disabled={running} onClick={onRunSetup}>
          {running ? "准备中..." : failed ? "重试" : "开始准备"}
        </button>
        <p className="setup-hint">
          首次准备需要下载 Python 环境与模型（VLM 约 2.15 GB），请保持网络畅通。
        </p>
      </div>
    </div>
  );
}
