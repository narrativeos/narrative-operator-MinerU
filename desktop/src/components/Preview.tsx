import { useEffect, useRef, useState } from "react";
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
  const [sourceMarkdown, setSourceMarkdown] = useState<string | null>(null);
  const [translatedMarkdown, setTranslatedMarkdown] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const file = job?.files[0] ?? null;
  const artifacts: Artifact[] =
    file?.output_files
      ? Object.entries(file.output_files)
          .filter(([, ref]) => ref !== null)
          .map(([format, ref]) => ({ format, file_id: (ref as { file_id: string }).file_id, bytes: (ref as { bytes: number }).bytes }))
      : [];

  // 判断是否处于翻译阶段（OCR 已完成，翻译进行中）。
  const isTranslating = job?.status === "running" && file?.progress?.stage === "translating";

  // 是否有原文产物（翻译完成后后端会写入 markdown_source）。
  const hasSource = file?.output_files?.markdown_source != null;

  // 追踪已 fetch 的 markdown 标识，避免轮询导致重复请求和内容闪烁。
  const lastFetchedKey = useRef<string | null>(null);

  // 拉取 markdown 预览：
  // - 翻译完成（有 markdown_source）：双列，分别拉取原文和译文
  // - 翻译中 / 普通模式：单列显示 markdown
  useEffect(() => {
    if (!job || !client || !file) return;
    const mdRef = file.output_files?.markdown;
    if (!mdRef) return;
    if (job.status !== "completed" && job.status !== "partial" && !isTranslating) return;

    const key = `${job.job_id}:${mdRef.file_id}`;
    if (lastFetchedKey.current === key) return;

    // job 切换时清空旧内容。
    if (lastFetchedKey.current !== null && !lastFetchedKey.current.startsWith(`${job.job_id}:`)) {
      setSourceMarkdown(null);
      setTranslatedMarkdown(null);
    }
    setError(null);
    let cancelled = false;
    setLoading(true);

    const fetchMd = (fileId: string) =>
      client.downloadArtifact(fileId).then((r) => new TextDecoder().decode(r.bytes));

    if (hasSource) {
      // 双列模式：同时拉取原文和译文。
      const srcRef = file.output_files!.markdown_source!;
      Promise.all([fetchMd(srcRef.file_id), fetchMd(mdRef.file_id)])
        .then(([src, trans]) => {
          if (cancelled) return;
          lastFetchedKey.current = key;
          setSourceMarkdown(src);
          setTranslatedMarkdown(trans);
        })
        .catch((e) => {
          if (cancelled) return;
          setError(e instanceof Error ? e.message : String(e));
        })
        .finally(() => {
          if (!cancelled) setLoading(false);
        });
    } else {
      // 单列模式：翻译中显示 OCR 结果，或普通模式显示 markdown。
      fetchMd(mdRef.file_id)
        .then((md) => {
          if (cancelled) return;
          lastFetchedKey.current = key;
          setTranslatedMarkdown(md);
        })
        .catch((e) => {
          if (cancelled) return;
          setError(e instanceof Error ? e.message : String(e));
        })
        .finally(() => {
          if (!cancelled) setLoading(false);
        });
    }

    return () => {
      cancelled = true;
    };
  }, [job?.job_id, job?.status, file, client, isTranslating, hasSource]);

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
        {isTranslating && (
          <span className="preview-stage translating">
            <span className="translate-spinner" />
            翻译中…（当前显示 OCR 结果）
          </span>
        )}
        {file.progress && job.status === "running" && !isTranslating && (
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

        {hasSource && (sourceMarkdown || translatedMarkdown) ? (
          <div className="preview-columns">
            <div className="preview-column">
              <div className="preview-column-header">原文</div>
              <div
                className="markdown"
                dangerouslySetInnerHTML={{ __html: marked.parse(sourceMarkdown || "", { async: false }) }}
              />
            </div>
            <div className="preview-column">
              <div className="preview-column-header">译文</div>
              <div
                className="markdown"
                dangerouslySetInnerHTML={{ __html: marked.parse(translatedMarkdown || "", { async: false }) }}
              />
            </div>
          </div>
        ) : translatedMarkdown ? (
          <div
            className="markdown"
            dangerouslySetInnerHTML={{ __html: marked.parse(translatedMarkdown, { async: false }) }}
          />
        ) : (
          !loading && !error && (
            <p className="muted">
              {isTranslating
                ? "等待 OCR 结果加载…"
                : job.status === "running" || job.status === "queued"
                  ? "解析完成后显示预览"
                  : "无预览内容"}
            </p>
          )
        )}
      </div>
    </div>
  );
}
