import { useCallback, useRef, useState } from "react";
import { pickFiles } from "../lib/tauri";

interface Props {
  files: string[];
  onChange: (files: string[]) => void;
  disabled: boolean;
}

function baseName(path: string): string {
  const parts = path.split(/[\\/]/);
  return parts[parts.length - 1] || path;
}

export default function DropZone({ files, onChange, disabled }: Props) {
  const [dragging, setDragging] = useState(false);
  const depth = useRef(0);

  const addPaths = useCallback(
    (paths: string[]) => {
      const valid = paths.filter((p) => p && p.length > 0);
      if (valid.length === 0) return;
      onChange(Array.from(new Set([...files, ...valid])));
    },
    [files, onChange],
  );

  const onDrop = useCallback(
    async (e: React.DragEvent) => {
      e.preventDefault();
      depth.current = 0;
      setDragging(false);
      if (disabled) return;
      // Tauri 在 Windows 上会把拖入文件的真实路径挂在 file.path。
      const fromDrop = Array.from(e.dataTransfer.files)
        .map((f) => (f as File & { path?: string }).path)
        .filter((p): p is string => Boolean(p));
      if (fromDrop.length > 0) {
        addPaths(fromDrop);
        return;
      }
      // 回退：打开文件选择对话框（macOS 拖拽不暴露路径）。
      const picked = await pickFiles();
      addPaths(picked);
    },
    [addPaths, disabled],
  );

  return (
    <div
      className={`dropzone ${dragging ? "dragging" : ""} ${disabled ? "disabled" : ""}`}
      onDragEnter={(e) => {
        e.preventDefault();
        depth.current += 1;
        setDragging(true);
      }}
      onDragLeave={(e) => {
        e.preventDefault();
        depth.current = Math.max(0, depth.current - 1);
        if (depth.current === 0) setDragging(false);
      }}
      onDragOver={(e) => e.preventDefault()}
      onDrop={onDrop}
    >
      <div className="dropzone-icon">⬆</div>
      <p>拖入文档，或</p>
      <button
        className="btn"
        disabled={disabled}
        onClick={async () => addPaths(await pickFiles())}
      >
        选择文件
      </button>
      {files.length > 0 && (
        <ul className="file-list">
          {files.map((f) => (
            <li key={f}>
              <span className="file-name" title={f}>
                {baseName(f)}
              </span>
              <button
                className="file-remove"
                onClick={() => onChange(files.filter((x) => x !== f))}
                aria-label="remove"
              >
                ×
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
