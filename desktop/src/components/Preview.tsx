import { useEffect, useState } from "react";
import { marked } from "marked";
import { ARTIFACT_FILE_SUFFIX, type Job, type V1Client } from "../api/v1";
import { saveArtifact } from "../lib/tauri";

interface Props {
  job: Job | null;
  client: V1Client | null;
  onBanner: (msg: string | null) => void;
}

interface Artifact {
  format: string;
  file_id: string;
  bytes: number;
}

export default function Preview({ job, client, onBanner }: Props) {
  const [markdown, setMarkdown] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const file = job?.files[0] ?? null;
  const artifacts: Artifact[] =
    file?.output_files
      ? Object.entries(file.output_files)
          .filter(([, ref]) => ref !== null)
          .map(([format, ref]) => ({ format, file_id: (ref as { file_id: string }).file_id, bytes: (ref as { bytes: number }).bytes }))
      : [];

  // 任务完成时拉取 markdown 预览。
  useEffect(() => {
    setMarkdown(null);
    setError(null);
    if (!job || !client || !file) return;
    if (job.status !== "completed" && job.status !== "partial") return;
    const mdRef = file.output_files?.markdown;
    if (!mdRef) return;
    let cancelled = false;
    setLoading(true);
    client
      .downloadArtifact(mdRef.file_id)
      .then((result) => {
        if (cancelled) return;
        setMarkdown(new TextDecoder().decode(result.bytes));
      })
      .catch((e) => {
        if (cancelled) return;
        setError(e instanceof Error ? e.message : String(e));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [job?.job_id, job?.status, file, client]);

  if (!job || !file) {
    return <div className="preview-empty">选择一个任务查看结果</div>;
  }

  const handleSave = async (artifact: Artifact) => {
    if (!client) return;
    try {
      // 服务端未返回 Content-Disposition（旧版 api-server）时，按服务端命名约定
      // `{源文件名}{格式后缀}` 兜底，保证保存的文件有正确后缀。
      const suffix = ARTIFACT_FILE_SUFFIX[artifact.format];
      const fallbackName = suffix ? `${file.name}${suffix}` : undefined;
      const result = await client.downloadArtifact(artifact.file_id, fallbackName);
      const saved = await saveArtifact(result.name, result.bytes);
      if (saved) onBanner(`已保存：${saved}`);
    } catch (e) {
      onBanner(`保存失败：${e instanceof Error ? e.message : String(e)}`);
    }
  };

  return (
    <div className="preview">
      <div className="preview-head">
        <span className="preview-title" title={file.name}>
          {file.name}
        </span>
        {file.error && <span className="job-status failed">{file.error.message}</span>}
        {file.progress && job.status === "running" && (
          <span className="preview-stage">
            第 {file.progress.current_page}/{file.progress.total_pages} 页
            {file.progress.stage ? ` · ${file.progress.stage}` : ""}
          </span>
        )}
      </div>

      {artifacts.length > 0 && (
        <div className="preview-actions">
          {artifacts.map((a) => (
            <button key={a.format} className="btn tiny" onClick={() => void handleSave(a)}>
              保存 {a.format}
            </button>
          ))}
        </div>
      )}

      <div className="preview-body">
        {loading && <p className="muted">加载预览中...</p>}
        {error && <p className="error-text">{error}</p>}
        {markdown && (
          <div
            className="markdown"
            dangerouslySetInnerHTML={{ __html: marked.parse(markdown, { async: false }) }}
          />
        )}
        {!loading && !error && !markdown && (
          <p className="muted">
            {job.status === "running" || job.status === "queued" ? "解析完成后显示预览" : "无预览内容"}
          </p>
        )}
      </div>
    </div>
  );
}
