import { useRef, useState } from "react";

const isCsv = (file) => file.name.toLowerCase().endsWith(".csv") || file.type === "text/csv";

// Accepts one or more CSV files (click to browse, or drag several at once).
export default function FileDropzone({ onFilesSelected, disabled, label }) {
  const inputRef = useRef(null);
  const [isDragging, setIsDragging] = useState(false);

  const pick = (fileList) => {
    const files = Array.from(fileList || []).filter(isCsv);
    if (files.length) onFilesSelected(files);
  };

  return (
    <div
      onDragOver={(e) => {
        e.preventDefault();
        if (!disabled) setIsDragging(true);
      }}
      onDragLeave={() => setIsDragging(false)}
      onDrop={(e) => {
        e.preventDefault();
        setIsDragging(false);
        if (!disabled) pick(e.dataTransfer.files);
      }}
      onClick={() => !disabled && inputRef.current?.click()}
      className={`flex cursor-pointer flex-col items-center justify-center gap-2 rounded-lg border-2 border-dashed px-6 py-10 text-center transition-colors ${
        disabled ? "cursor-not-allowed opacity-60" : "hover:border-ink"
      } ${isDragging ? "border-ink bg-surface-soft" : "border-hairline"}`}
    >
      <input
        ref={inputRef}
        type="file"
        accept=".csv,text/csv"
        multiple
        className="hidden"
        disabled={disabled}
        onChange={(e) => {
          pick(e.target.files);
          e.target.value = "";
        }}
      />
      <span className="text-sm font-medium text-ink">
        {label || "Drag CSV files here, or click to browse"}
      </span>
      <span className="text-xs text-muted">Only .csv files. You can pick several at once.</span>
    </div>
  );
}
