import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { V1Client, type Job, type TierInfo } from "./api/v1";
import {
  getConnection,
  onSetupProgress,
  platformInfo,
  runSetup,
  serviceStatus,
  setConnection,
  setupStatus,
  startServices,
  stopServices,
  type ConnectionConfig,
  type ConnectionMode,
  type PlatformInfo,
  type ServiceStatus,
  type SetupState,
} from "./lib/tauri";
import SetupWizard from "./components/SetupWizard";
import DropZone from "./components/DropZone";
import ParseForm from "./components/ParseForm";
import JobList from "./components/JobList";
import Preview from "./components/Preview";
import StatusBar from "./components/StatusBar";

const ACTIVE_STATUSES = new Set(["queued", "running"]);

export default function App() {
  const [setup, setSetup] = useState<SetupState | null>(null);
  const [platform, setPlatform] = useState<PlatformInfo | null>(null);
  const [service, setService] = useState<ServiceStatus | null>(null);
  const [connection, setConn] = useState<ConnectionConfig | null>(null);
  const [tiers, setTiers] = useState<TierInfo[]>([]);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [pendingFiles, setPendingFiles] = useState<string[]>([]);
  const [banner, setBanner] = useState<string | null>(null);
  const clientRef = useRef<V1Client | null>(null);
  const autoStarted = useRef(false);

  const isExternal = connection?.mode === "external";

  // ── 初始化：setup 状态 + 平台信息 + 连接配置 ─────────────────────
  useEffect(() => {
    let unlisten: (() => void) | undefined;
    (async () => {
      const [s, p, c] = await Promise.all([setupStatus(), platformInfo(), getConnection()]);
      setSetup(s);
      setPlatform(p);
      setConn(c);
      // 无条件注册进度监听：用户点击"开始准备"后，Rust 侧通过
      // setup-progress 事件推送进度；若仅在初始 phase 为 running/failed
      // 时注册，idle 状态下启动 setup 将收不到任何进度更新。
      unlisten = await onSetupProgress((event) => {
        if (event.done) {
          setSetup({
            phase: event.error ? "failed" : "ready",
            step: event.step,
            detail: event.detail,
            error: event.error,
          });
        } else {
          setSetup((prev) => ({
            phase: "running",
            step: event.step,
            detail: event.detail,
            error: prev?.error ?? null,
          }));
        }
      });
    })();
    return () => unlisten?.();
  }, []);

  // ── 服务状态轮询（5s）────────────────────────────────────────────
  // managed：轮询本地监管的 api-server；external：直接健康检查用户提供的 API。
  const refreshService = useCallback(async () => {
    if (isExternal) {
      const url = connection?.external_url;
      if (!url) return;
      if (!clientRef.current || clientRef.current.baseUrl !== url) {
        clientRef.current = new V1Client(url);
      }
      try {
        const health = await clientRef.current.health();
        setService({
          running: true,
          healthy: true,
          api_port: null,
          vlm_port: null,
          engine: "external",
          version: health.version,
        });
        try {
          const t = await clientRef.current.tiers();
          setTiers(t.data);
        } catch {
          // tiers 暂时不可用，保持旧值
        }
      } catch {
        setService({
          running: false,
          healthy: false,
          api_port: null,
          vlm_port: null,
          engine: "external",
          version: null,
        });
      }
      return;
    }
    try {
      const s = await serviceStatus();
      setService(s);
      if (s.healthy && s.api_port) {
        const url = `http://127.0.0.1:${s.api_port}`;
        if (!clientRef.current || clientRef.current.baseUrl !== url) {
          clientRef.current = new V1Client(url);
        }
        try {
          const t = await clientRef.current.tiers();
          setTiers(t.data);
        } catch {
          // tiers 暂时不可用（模型预加载中），保持旧值
        }
      }
    } catch {
      setService(null);
    }
  }, [isExternal, connection?.external_url]);

  useEffect(() => {
    if (isExternal) {
      refreshService();
      const timer = setInterval(refreshService, 5000);
      return () => clearInterval(timer);
    }
    if (!setup || setup.phase !== "ready") return;

    // 首次进入 ready 状态时自动启动服务（每次会话仅触发一次）。
    if (!autoStarted.current) {
      autoStarted.current = true;
      (async () => {
        try {
          const s = await serviceStatus();
          if (!s.running) {
            await startServices();
          }
        } catch (e) {
          setBanner(`auto-start failed: ${e instanceof Error ? e.message : String(e)}`);
        }
        refreshService();
      })();
    }

    refreshService();
    const timer = setInterval(refreshService, 5000);
    return () => clearInterval(timer);
  }, [setup, isExternal, refreshService]);

  // ── 保存连接配置（切换 managed / external）──────────────────────
  const handleSaveConnection = useCallback(
    async (mode: ConnectionMode, url: string | null) => {
      const next = await setConnection(mode, url);
      setConn(next);
      clientRef.current = null;
      setService(null);
      setTiers([]);
      if (mode === "external") {
        // 切到外部 API 时停掉本地监管的服务，避免孤儿进程占端口。
        await stopServices().catch(() => {});
      }
      await refreshService();
    },
    [refreshService],
  );

  // ── 活跃任务轮询（2s）────────────────────────────────────────────
  const jobsRef = useRef<Job[]>([]);
  useEffect(() => {
    jobsRef.current = jobs;
  }, [jobs]);

  useEffect(() => {
    if (!service?.healthy) return;
    const timer = setInterval(async () => {
      const client = clientRef.current;
      if (!client) return;
      const active = jobsRef.current.filter((j) => ACTIVE_STATUSES.has(j.status));
      if (active.length === 0) return;
      const updated = await Promise.all(active.map((j) => client.getJob(j.job_id).catch(() => j)));
      setJobs((cur) => {
        const byId = new Map(cur.map((j) => [j.job_id, j]));
        for (const j of updated) byId.set(j.job_id, j);
        return Array.from(byId.values());
      });
    }, 2000);
    return () => clearInterval(timer);
  }, [service?.healthy]);

  const selectedJob = useMemo(
    () => jobs.find((j) => j.job_id === selectedJobId) ?? null,
    [jobs, selectedJobId],
  );

  // external 模式不依赖本地运行时，跳过首次启动向导。
  const showSetup = !isExternal && setup !== null && setup.phase !== "ready";

  return (
    <div className="app">
      {banner && (
        <div className="banner" onClick={() => setBanner(null)}>
          {banner}
        </div>
      )}
      {showSetup ? (
        <SetupWizard
          setup={setup}
          platform={platform}
          onRunSetup={async () => {
            // 立即进入 running 状态：禁用按钮并展示进度，避免重复点击。
            setSetup({ phase: "running", step: "uv", detail: "checking uv...", error: null });
            try {
              await runSetup();
            } catch (e) {
              const message = e instanceof Error ? e.message : String(e);
              if (message.includes("already in progress")) {
                // 已有 setup 在后台运行，其进度事件会持续驱动 UI，无需报错。
                return;
              }
              setSetup({ phase: "failed", step: "uv", detail: "", error: message });
              setBanner(`setup failed: ${message}`);
            }
          }}
        />
      ) : (
        <div className="main">
          <div className="left">
            <DropZone files={pendingFiles} onChange={setPendingFiles} disabled={!service?.healthy} />
            <ParseForm
              tiers={tiers}
              files={pendingFiles}
              disabled={!service?.healthy}
              onSubmit={async (opts) => {
                const client = clientRef.current;
                if (!client || pendingFiles.length === 0) return;
                try {
                  const job = await client.createJob({
                    files: pendingFiles.map((path) => ({
                      source: { type: "local" as const, path },
                      page_range: opts.pageRange || undefined,
                    })),
                    tier: opts.tier,
                    ocr_mode: opts.ocrMode,
                    output_formats: opts.translateEnabled
                      ? ["markdown", "middle_json", "zip", "layout_pdf"]
                      : ["markdown", "middle_json", "zip"],
                    translate: opts.translateEnabled
                      ? { lang_in: "auto", lang_out: opts.translateLangOut }
                      : undefined,
                  });
                  setJobs((prev) => [job, ...prev]);
                  setSelectedJobId(job.job_id);
                  setPendingFiles([]);
                } catch (e) {
                  setBanner(`submit failed: ${e instanceof Error ? e.message : String(e)}`);
                }
              }}
            />
            <JobList
              jobs={jobs}
              selectedJobId={selectedJobId}
              onSelect={setSelectedJobId}
              onCancel={async (jobId) => {
                const client = clientRef.current;
                if (!client) return;
                try {
                  await client.cancelJob(jobId);
                  const job = await client.getJob(jobId).catch(() => null);
                  if (job) setJobs((prev) => prev.map((j) => (j.job_id === jobId ? job : j)));
                } catch (e) {
                  setBanner(`cancel failed: ${e instanceof Error ? e.message : String(e)}`);
                }
              }}
            />
          </div>
          <div className="right">
            <Preview job={selectedJob} client={clientRef.current} onBanner={setBanner} />
          </div>
          <StatusBar
            service={service}
            platform={platform}
            connection={connection}
            onStop={async () => {
              await stopServices();
              await refreshService();
            }}
            onStart={async () => {
              try {
                await startServices();
                await refreshService();
              } catch (e) {
                setBanner(`start services failed: ${e instanceof Error ? e.message : String(e)}`);
              }
            }}
            onSaveConnection={async (mode, url) => {
              try {
                await handleSaveConnection(mode, url);
              } catch (e) {
                setBanner(`save connection failed: ${e instanceof Error ? e.message : String(e)}`);
                throw e;
              }
            }}
          />
        </div>
      )}
    </div>
  );
}
