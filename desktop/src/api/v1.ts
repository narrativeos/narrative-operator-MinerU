/**
 * MinerU V1 HTTP API 客户端。
 *
 * 契约来源：mineru/parser/api_server.py（HealthResponse / TierListResponse /
 * CreateJobRequest / JobAsyncResponse / OutputFiles / FileProgress）。
 * 桌面端只消费 V1 公开契约，不依赖任何私有接口。
 */

export type JobStatus = "queued" | "running" | "completed" | "partial" | "failed" | "canceled";
export type OcrMode = "auto" | "txt" | "ocr";

/** fork 扩展：翻译请求（仅 Local Parse Server 支持）。 */
export interface TranslateRequest {
  lang_in?: string;
  lang_out?: string;
}

export interface HealthInfo {
  status: string;
  version: string;
  features: {
    webhook?: boolean;
    output_formats?: string[];
    sources?: string[];
  };
}

export interface TierInfo {
  id: string;
  description: string;
  current_model?: string | null;
}

export interface OutputFileRef {
  file_id: string;
  bytes: number;
}

/** 产物格式 → 文件后缀（与 api-server `_run_job` 的产物命名约定一致）。 */
export const ARTIFACT_FILE_SUFFIX: Record<string, string> = {
  markdown: ".md",
  markdown_source: ".source.md",
  middle_json: ".middle.json",
  structured_content: ".structured_content.json",
  layout_quality: ".layout_quality.json",
  layout_pdf: ".layout.pdf",
  layout_pdf_translated: ".layout_translated.pdf",
  html: ".html",
  latex: ".tex",
  docx: ".docx",
  zip: ".zip",
};

export interface FileProgress {
  current_page: number;
  total_pages: number;
  stage: string;
}

export interface JobFileResult {
  file_id?: string | null;
  name: string;
  page_range: string;
  status: string;
  parse?: { model_used?: string | null; duration_ms?: number | null } | null;
  output_files?: Record<string, OutputFileRef | null> | null;
  progress?: FileProgress | null;
  error?: { code: string; message: string } | null;
}

export interface Job {
  job_id: string;
  status: JobStatus;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  tier?: string;
  output_formats?: string[];
  progress?: { completed: number; failed: number; total: number } | null;
  files: JobFileResult[];
}

export interface JobListItem {
  job_id: string;
  status: JobStatus;
  created_at: string;
  file_count: number;
}

export class V1ApiError extends Error {
  constructor(
    public code: string,
    message: string,
    public httpStatus?: number,
  ) {
    super(message);
    this.name = "V1ApiError";
  }
}

export class V1Client {
  constructor(public readonly baseUrl: string) {}

  private async request<T>(path: string, init?: RequestInit): Promise<T> {
    const resp = await fetch(this.baseUrl + path, init);
    if (!resp.ok) {
      let code = `http_${resp.status}`;
      let message = resp.statusText || `HTTP ${resp.status}`;
      try {
        const body = (await resp.json()) as { error?: { code?: string; message?: string } };
        if (body?.error) {
          code = body.error.code ?? code;
          message = body.error.message ?? message;
        }
      } catch {
        // 非 JSON 错误体，保留默认信息
      }
      throw new V1ApiError(code, message, resp.status);
    }
    if (resp.status === 204) {
      return undefined as T;
    }
    return (await resp.json()) as T;
  }

  health(): Promise<HealthInfo> {
    return this.request("/v1/health");
  }

  tiers(): Promise<{ object: string; data: TierInfo[] }> {
    return this.request("/v1/tiers");
  }

  createJob(req: {
    files: { source: { type: "local"; path: string }; page_range?: string }[];
    tier?: string | null;
    ocr_mode?: OcrMode;
    output_formats?: string[];
    translate?: TranslateRequest;
  }): Promise<Job> {
    return this.request("/v1/parse/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(req),
    });
  }

  getJob(jobId: string): Promise<Job> {
    return this.request(`/v1/parse/jobs/${jobId}`);
  }

  cancelJob(jobId: string): Promise<{ job_id: string; status: "canceled"; canceled_at: string }> {
    return this.request(`/v1/parse/jobs/${jobId}`, { method: "DELETE" });
  }

  listJobs(): Promise<{ object: string; data: JobListItem[] }> {
    return this.request("/v1/parse/jobs");
  }

  /** 下载产物字节（Files API）。无 Content-Disposition 时用 fallbackName 兜底。 */
  async downloadArtifact(fileId: string, fallbackName?: string): Promise<{ name: string; bytes: Uint8Array }> {
    const resp = await fetch(`${this.baseUrl}/v1/files/${fileId}/content`);
    if (!resp.ok) {
      throw new V1ApiError(`http_${resp.status}`, `download failed: HTTP ${resp.status}`, resp.status);
    }
    const cd = resp.headers.get("Content-Disposition") ?? "";
    const match = /filename\*?=(?:UTF-8''|")?([^";]+)"?/i.exec(cd);
    const name = match ? decodeURIComponent(match[1]) : (fallbackName ?? `${fileId}.bin`);
    const bytes = new Uint8Array(await resp.arrayBuffer());
    return { name, bytes };
  }
}
