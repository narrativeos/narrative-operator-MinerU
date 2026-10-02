/** Rust 侧 Tauri 命令的类型化封装。 */

import { invoke } from "@tauri-apps/api/core";
import { listen, type UnlistenFn } from "@tauri-apps/api/event";

export type SetupPhase = "idle" | "running" | "ready" | "failed";

export interface SetupState {
  phase: SetupPhase;
  step: string;
  detail: string;
  error: string | null;
}

export interface SetupProgressEvent {
  step: string;
  detail: string;
  done: boolean;
  error: string | null;
}

export interface PlatformInfo {
  os: "windows" | "macos" | "linux" | "other";
  arch: string;
  has_nvidia: boolean;
  vlm_plan: "lmdeploy" | "vllm" | "mlx" | "inline-llama-cpp";
}

export type ConnectionMode = "managed" | "external";

export interface ConnectionConfig {
  mode: ConnectionMode;
  external_url: string | null;
}

export interface TranslateConfig {
  api_key: string;
  base_url: string;
  model: string;
  max_concurrency: number;
}

export interface ServiceStatus {
  running: boolean;
  healthy: boolean;
  api_port: number | null;
  vlm_port: number | null;
  engine: string;
  version: string | null;
}

export const setupStatus = (): Promise<SetupState> => invoke<SetupState>("setup_status");
export const platformInfo = (): Promise<PlatformInfo> => invoke<PlatformInfo>("platform_info");
export const runSetup = (): Promise<void> => invoke<void>("run_setup");
export const getConnection = (): Promise<ConnectionConfig> => invoke<ConnectionConfig>("get_connection");
export const setConnection = (mode: ConnectionMode, externalUrl: string | null): Promise<ConnectionConfig> =>
  invoke<ConnectionConfig>("set_connection", { mode, externalUrl });
export const getTranslateConfig = (): Promise<TranslateConfig> => invoke<TranslateConfig>("get_translate_config");
export const setTranslateConfig = (apiKey: string, baseUrl: string, model: string, maxConcurrency: number): Promise<TranslateConfig> =>
  invoke<TranslateConfig>("set_translate_config", { apiKey, baseUrl, model, maxConcurrency });
export const serviceStatus = (): Promise<ServiceStatus> => invoke<ServiceStatus>("service_status");
export const serviceLogs = (): Promise<string[]> => invoke<string[]>("service_logs");
export const startServices = (): Promise<ServiceStatus> => invoke<ServiceStatus>("start_services");
export const stopServices = (): Promise<void> => invoke<void>("stop_services");
export const pickFiles = (): Promise<string[]> => invoke<string[]>("pick_files");
export const saveArtifact = (filename: string, bytes: Uint8Array): Promise<string> =>
  invoke<string>("save_artifact", { filename, bytes: Array.from(bytes) });
export const openPath = (path: string): Promise<void> => invoke<void>("open_path", { path });

export const onSetupProgress = (cb: (event: SetupProgressEvent) => void): Promise<UnlistenFn> =>
  listen<SetupProgressEvent>("setup-progress", (event) => cb(event.payload));
