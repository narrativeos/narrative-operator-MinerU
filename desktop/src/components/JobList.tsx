import type { Job } from "../api/v1";

interface Props {
  jobs: Job[];
  selectedJobId: string | null;
  onSelect: (jobId: string) => void;
  onCancel: (jobId: string) => void;
}

const STATUS_LABEL: Record<string, string> = {
  queued: "排队中",
  running: "解析中",
  completed: "已完成",
  partial: "部分完成",
  failed: "失败",
  canceled: "已取消",
};

/** 根据文件进度阶段覆盖任务状态标签（如翻译阶段显示"翻译中"）。 */
function effectiveStatusLabel(job: Job): string {
  const runningFile = job.files.find((f) => f.status === "running" && f.progress);
  if (job.status === "running" && runningFile?.progress?.stage === "translating") {
    return "翻译中";
  }
  return STATUS_LABEL[job.status] ?? job.status;
}

function jobProgress(job: Job): number | null {
  if (job.status === "completed") return 100;
  if (job.status === "failed" || job.status === "canceled") return null;
  // 优先使用页级进度（running 期间）。
  const runningFile = job.files.find((f) => f.status === "running" && f.progress);
  if (runningFile?.progress && runningFile.progress.total_pages > 0) {
    return Math.round((runningFile.progress.current_page / runningFile.progress.total_pages) * 100);
  }
  if (job.progress && job.progress.total > 0) {
    return Math.round((job.progress.completed / job.progress.total) * 100);
  }
  return null;
}

export default function JobList({ jobs, selectedJobId, onSelect, onCancel }: Props) {
  if (jobs.length === 0) {
    return <div className="joblist-empty">暂无任务 — 拖入文档开始解析</div>;
  }
  return (
    <div className="joblist">
      {jobs.map((job) => {
        const pct = jobProgress(job);
        const active = job.status === "queued" || job.status === "running";
        return (
          <div
            key={job.job_id}
            className={`job ${job.job_id === selectedJobId ? "selected" : ""}`}
            onClick={() => onSelect(job.job_id)}
          >
            <div className="job-head">
              <span className="job-name" title={job.files.map((f) => f.name).join(", ")}>
                {job.files[0]?.name ?? job.job_id}
                {job.files.length > 1 && ` 等 ${job.files.length} 个文件`}
              </span>
              <span className={`job-status ${job.status}`}>
                {effectiveStatusLabel(job)}
              </span>
            </div>
            {pct !== null && (
              <div className="progress">
                <div className="progress-bar" style={{ width: `${pct}%` }} />
              </div>
            )}
            <div className="job-meta">
              <span>{job.tier ?? "auto"}</span>
              <span>{new Date(job.created_at).toLocaleTimeString()}</span>
              {active && (
                <button
                  className="btn tiny"
                  onClick={(e) => {
                    e.stopPropagation();
                    void onCancel(job.job_id);
                  }}
                >
                  取消
                </button>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}
