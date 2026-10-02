import { useEffect, useState } from "react";
import type { OcrMode, TierInfo } from "../api/v1";

export interface ParseOptions {
  tier: string | null;
  ocrMode: OcrMode;
  pageRange: string;
  translateEnabled: boolean;
  translateLangOut: string;
}

/** 固定目标语言下拉（ISO 639-1 小写代码，与服务端 translate.lang_out 约定一致）。 */
const TARGET_LANGUAGES: { code: string; label: string }[] = [
  { code: "zh", label: "中文" },
  { code: "en", label: "English" },
  { code: "ja", label: "日本語" },
  { code: "ko", label: "한국어" },
  { code: "fr", label: "Français" },
  { code: "de", label: "Deutsch" },
  { code: "es", label: "Español" },
  { code: "ru", label: "Русский" },
];

interface Props {
  tiers: TierInfo[];
  files: string[];
  disabled: boolean;
  onSubmit: (opts: ParseOptions) => void;
}

export default function ParseForm({ tiers, files, disabled, onSubmit }: Props) {
  const [tier, setTier] = useState<string>("standard");
  const [ocrMode, setOcrMode] = useState<OcrMode>("auto");
  const [pageRange, setPageRange] = useState<string>("");
  const [translateEnabled, setTranslateEnabled] = useState(false);
  const [translateLangOut, setTranslateLangOut] = useState<string>("zh");
  const [submitting, setSubmitting] = useState(false);

  // 服务报告的可用档位变化时，校正当前选择。
  useEffect(() => {
    if (tiers.length > 0 && !tiers.some((t) => t.id === tier)) {
      setTier(tiers[tiers.length - 1].id);
    }
  }, [tiers, tier]);

  const hasPdf = files.some((f) => f.toLowerCase().endsWith(".pdf"));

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

      <div className="field">
        <label className="checkbox-label">
          <input
            type="checkbox"
            checked={translateEnabled}
            onChange={(e) => setTranslateEnabled(e.target.checked)}
            disabled={disabled}
          />
          翻译
        </label>
        {translateEnabled && (
          <>
            <select
              value={translateLangOut}
              onChange={(e) => setTranslateLangOut(e.target.value)}
              disabled={disabled}
            >
              {TARGET_LANGUAGES.map((l) => (
                <option key={l.code} value={l.code}>
                  {l.label}
                </option>
              ))}
            </select>
            <small>源语言自动检测；译文将写入 markdown / middle_json / zip，并产出译文版面 layout.pdf。</small>
          </>
        )}
      </div>

      <button
        className="btn primary"
        disabled={disabled || files.length === 0 || submitting}
        onClick={async () => {
          setSubmitting(true);
          try {
            onSubmit({ tier: tier || null, ocrMode, pageRange, translateEnabled, translateLangOut });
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
