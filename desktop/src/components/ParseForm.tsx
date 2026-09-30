import { useEffect, useState } from "react";
import type { OcrMode, TierInfo } from "../api/v1";

export interface ParseOptions {
  tier: string | null;
  ocrMode: OcrMode;
  outputFormats: string[];
  pageRange: string;
}

interface Props {
  tiers: TierInfo[];
  files: string[];
  disabled: boolean;
  onSubmit: (opts: ParseOptions) => void;
}

const DEFAULT_FORMATS = ["markdown", "middle_json", "zip"];

export default function ParseForm({ tiers, files, disabled, onSubmit }: Props) {
  const [tier, setTier] = useState<string>("standard");
  const [ocrMode, setOcrMode] = useState<OcrMode>("auto");
  const [formats, setFormats] = useState<string[]>(DEFAULT_FORMATS);
  const [pageRange, setPageRange] = useState<string>("");
  const [submitting, setSubmitting] = useState(false);

  // 服务报告的可用档位变化时，校正当前选择。
  useEffect(() => {
    if (tiers.length > 0 && !tiers.some((t) => t.id === tier)) {
      setTier(tiers[tiers.length - 1].id);
    }
  }, [tiers, tier]);

  const hasPdf = files.some((f) => f.toLowerCase().endsWith(".pdf"));

  const toggleFormat = (fmt: string) => {
    setFormats((prev) =>
      prev.includes(fmt) ? prev.filter((f) => f !== fmt) : [...prev, fmt],
    );
  };

  return (
    <div className="parse-form">
      <div className="field">
        <label>解析档位</label>
        <select value={tier} onChange={(e) => setTier(e.target.value)} disabled={disabled}>
          {tiers.length === 0 && <option value="standard">standard（等待服务就绪）</option>}
          {tiers.map((t) => (
            <option key={t.id} value={t.id}>
              {t.id}
            </option>
          ))}
        </select>
        {tiers.find((t) => t.id === tier)?.description && (
          <small>{tiers.find((t) => t.id === tier)?.description}</small>
        )}
      </div>

      <div className="field">
        <label>OCR 模式</label>
        <select value={ocrMode} onChange={(e) => setOcrMode(e.target.value as OcrMode)} disabled={disabled}>
          <option value="auto">auto（自动检测）</option>
          <option value="txt">txt（原生文本）</option>
          <option value="ocr">ocr（强制 OCR）</option>
        </select>
      </div>

      <div className="field">
        <label>输出格式</label>
        <div className="checkboxes">
          {["markdown", "middle_json", "zip"].map((fmt) => (
            <label key={fmt} className="checkbox">
              <input
                type="checkbox"
                checked={formats.includes(fmt)}
                onChange={() => toggleFormat(fmt)}
                disabled={disabled}
              />
              {fmt}
            </label>
          ))}
        </div>
      </div>

      {hasPdf && (
        <div className="field">
          <label>页范围（PDF，可选）</label>
          <input
            type="text"
            placeholder="如 1-5,8 或 all"
            value={pageRange}
            onChange={(e) => setPageRange(e.target.value)}
            disabled={disabled}
          />
        </div>
      )}

      <button
        className="btn primary"
        disabled={disabled || files.length === 0 || submitting || formats.length === 0}
        onClick={async () => {
          setSubmitting(true);
          try {
            onSubmit({ tier: tier || null, ocrMode, outputFormats: formats, pageRange });
          } finally {
            setSubmitting(false);
          }
        }}
      >
        {submitting ? "提交中..." : `开始解析（${files.length} 个文件）`}
      </button>
    </div>
  );
}
