import { useState } from "react";
import type { ConnectionConfig, ConnectionMode, PlatformInfo, ServiceStatus } from "../lib/tauri";

interface Props {
  service: ServiceStatus | null;
  platform: PlatformInfo | null;
  connection: ConnectionConfig | null;
  onStart: () => void;
  onStop: () => void;
  onSaveConnection: (mode: ConnectionMode, url: string | null) => Promise<void>;
}

export default function StatusBar({ service, platform, connection, onStart, onStop, onSaveConnection }: Props) {
  const running = service?.running ?? false;
  const healthy = service?.healthy ?? false;
  const isExternal = connection?.mode === "external";
  const [showSettings, setShowSettings] = useState(false);
  const [mode, setMode] = useState<ConnectionMode>(connection?.mode ?? "managed");
  const [url, setUrl] = useState(connection?.external_url ?? "");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const localApiUrl = healthy && !isExternal ? `http://127.0.0.1:${service?.api_port ?? 8401}` : null;

  const copyUrl = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      // fallback
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      document.body.removeChild(ta);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    }
  };

  const openSettings = () => {
    setMode(connection?.mode ?? "managed");
    setUrl(connection?.external_url ?? "");
    setError(null);
    setShowSettings(true);
  };

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await onSaveConnection(mode, mode === "external" ? url : null);
      setShowSettings(false);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="statusbar">
      <span className={`status-dot ${healthy ? "ok" : running ? "warn" : "off"}`} />
      <span className="status-text" title={isExternal ? connection?.external_url ?? "" : undefined}>
        {isExternal
          ? healthy
            ? `外部 API · ${connection?.external_url}${service?.version ? ` · MinerU ${service.version}` : ""}`
            : `外部 API 不可达 · ${connection?.external_url ?? ""}`
          : healthy
            ? `服务运行中 · API :${service?.api_port} · ${service?.engine ?? ""}${service?.version ? ` · MinerU ${service.version}` : ""}`
            : running
              ? "服务启动中..."
              : "服务未启动"}
      </span>
      {platform && (
        <span className="status-platform">
          {platform.os} · {platform.has_nvidia ? "NVIDIA" : "CPU"}
        </span>
      )}
      <span className="status-actions">
        {!isExternal &&
          (running ? (
            <button className="btn tiny" onClick={onStop}>
              停止服务
            </button>
          ) : (
            <button className="btn tiny" onClick={onStart}>
              启动服务
            </button>
          ))}
        <button className="btn tiny" onClick={openSettings}>
          连接设置
        </button>
      </span>

      {showSettings && (
        <div className="modal-backdrop" onClick={() => setShowSettings(false)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <h3>API 连接设置</h3>
            <p className="modal-hint">
              本地托管：由桌面端启动并监管 api-server（需要完成首次准备）。
              <br />
              外部 API：连接你自行启动的 API（CLI / 脚本 / 远程服务器），桌面端不启动任何进程。
            </p>
            <label className="radio-row">
              <input
                type="radio"
                name="conn-mode"
                checked={mode === "managed"}
                onChange={() => setMode("managed")}
              />
              本地托管（随桌面端启动）
            </label>
            <label className="radio-row">
              <input
                type="radio"
                name="conn-mode"
                checked={mode === "external"}
                onChange={() => setMode("external")}
              />
              外部 API（独立启动）
            </label>
            {mode === "managed" && localApiUrl && (
              <div className="api-endpoint">
                <span className="api-endpoint-label">API 地址</span>
                <code className="api-endpoint-url">{localApiUrl}</code>
                <button className="btn tiny" onClick={() => void copyUrl(localApiUrl)}>
                  {copied ? "✓ 已复制" : "复制"}
                </button>
              </div>
            )}
            {mode === "managed" && !localApiUrl && (
              <p className="modal-hint" style={{ marginTop: 8 }}>
                服务启动后将显示 API 地址。
              </p>
            )}
            {mode === "external" && (
              <input
                className="url-input"
                type="text"
                placeholder="http://127.0.0.1:8401"
                value={url}
                onChange={(e) => setUrl(e.target.value)}
              />
            )}
            {error && <div className="modal-error">{error}</div>}
            <div className="modal-actions">
              <button className="btn" onClick={() => setShowSettings(false)}>
                取消
              </button>
              <button className="btn primary" disabled={saving} onClick={save}>
                {saving ? "保存中..." : "保存"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

