import { useEffect, useState } from "react";
import Card from "../components/Card.jsx";
import Button from "../components/Button.jsx";
import FileDropzone from "../components/FileDropzone.jsx";
import ColumnMatcher from "../components/ColumnMatcher.jsx";
import UploadHistory from "../components/UploadHistory.jsx";
import { extractErrorMessage } from "../api/client.js";
import { uploadStoresCsv } from "../api/stores.js";
import { uploadProductsCsv } from "../api/products.js";
import { uploadInventoryCsv } from "../api/inventory.js";
import { uploadSalesCsv } from "../api/sales.js";
import { getColumnMappings, saveColumnMapping } from "../api/columnMappings.js";
import { readCsvPreview } from "../utils/csvPreview.js";
import { DATE_FIELD_KEYS, guessDateFormat, guessMapping, missingRequiredFields } from "../utils/csvFields.js";

const TABS = [
  { key: "stores", label: "Stores", upload: uploadStoresCsv },
  { key: "products", label: "Products", upload: uploadProductsCsv },
  { key: "inventory", label: "Inventory batches", upload: uploadInventoryCsv },
  { key: "sales", label: "Sales", upload: uploadSalesCsv },
];

// "sales-2026-02.csv" before "sales-2026-10.csv", "part-2" before "part-10".
const byName = (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: "base" });
const sameHeaders = (a, b) => a.length === b.length && a.every((h, i) => h === b[i]);

function UploadPanel({ tab, saved, onSaved, onUploaded }) {
  const [files, setFiles] = useState([]);
  const [preview, setPreview] = useState(null);
  const [mapping, setMapping] = useState({});
  const [dateFormat, setDateFormat] = useState("YYYY-MM-DD");
  const [remember, setRemember] = useState(true);
  const [progress, setProgress] = useState(0);
  const [uploading, setUploading] = useState(false);
  const [statuses, setStatuses] = useState([]); // per file: { name, state, result?, error? }
  const [error, setError] = useState("");

  const reset = () => {
    setFiles([]);
    setPreview(null);
    setMapping({});
  };

  const handleFilesSelected = async (selected) => {
    setError("");
    setStatuses([]);
    setPreview(null);
    const sorted = [...selected].sort(byName);
    try {
      // Column matching is done once, on the first file; the others must have the same columns.
      const previews = await Promise.all(sorted.map((f) => readCsvPreview(f)));
      const first = previews[0];
      const different = sorted.filter((_, i) => !sameHeaders(previews[i].headers, first.headers));
      if (different.length) {
        throw new Error(
          `These files have different columns from ${sorted[0].name}: ${different.map((f) => f.name).join(", ")}. Upload them separately.`,
        );
      }
      const guessed = guessMapping(tab.key, first.headers, saved?.mapping);
      const dateValues = DATE_FIELD_KEYS.filter((k) => guessed[k]).flatMap((k) =>
        first.rows.map((row) => row[guessed[k]]),
      );
      setFiles(sorted);
      setPreview(first);
      setMapping(guessed);
      setDateFormat(saved?.dateFormat || guessDateFormat(dateValues));
    } catch (err) {
      setError(err.message || "Couldn't read these files.");
      setFiles([]);
    }
  };

  const missing = preview ? missingRequiredFields(tab.key, mapping) : [];
  const usesDates = DATE_FIELD_KEYS.some((k) => mapping[k]);

  const handleUpload = async () => {
    if (!files.length || !preview || missing.length) return;
    setUploading(true);
    setError("");
    setProgress(0);
    const csvOptions = {
      mapping,
      separator: preview.separator,
      dateFormat: usesDates ? dateFormat : undefined,
    };
    const queue = files.map((f) => ({ name: f.name, state: "waiting" }));
    setStatuses(queue);
    const update = (i, patch) => {
      queue[i] = { ...queue[i], ...patch };
      setStatuses([...queue]);
    };

    // One file at a time, in name order: sales take stock from batches in date
    // order, so a later month must not be applied before an earlier one.
    let failed = false;
    for (let i = 0; i < files.length; i += 1) {
      update(i, { state: "uploading" });
      try {
        const result = await tab.upload(
          files[i],
          (pct) => setProgress(Math.round(((i + pct / 100) / files.length) * 100)),
          csvOptions,
        );
        update(i, { state: "done", result });
      } catch (err) {
        update(i, { state: "failed", error: extractErrorMessage(err, "Upload failed.") });
        failed = true;
        break;
      }
      onUploaded();
    }
    if (failed) {
      onUploaded(); // a failed upload is still recorded in the history
      setError("Stopped at the file that failed. Files after it were not uploaded. Fix it and upload the rest.");
    } else {
      reset();
      if (remember) {
        saveColumnMapping(tab.key, csvOptions)
          .then(() => onSaved(tab.key, csvOptions))
          .catch(() => {}); // remembering is a convenience; the upload already worked
      }
    }
    setUploading(false);
  };

  const finished = statuses.filter((s) => s.result);
  const totals = finished.reduce(
    (sum, s) => ({
      processed: sum.processed + (s.result.totalProcessed || 0),
      skipped: sum.skipped + (s.result.totalSkipped || 0),
    }),
    { processed: 0, skipped: 0 },
  );
  const skippedRows = finished.flatMap((s) =>
    (s.result.skippedRows || []).map((row) => ({ ...row, file: s.name })),
  );
  const truncated = finished.some((s) => s.result.skippedRowsTruncated);
  const multi = statuses.length > 1;

  const dropLabel = files.length
    ? files.length === 1
      ? files[0].name
      : `${files.length} files: ${files[0].name} ... ${files[files.length - 1].name}`
    : null;

  return (
    <Card>
      <p className="mb-4 text-sm text-muted">
        Any CSV export works: after you choose files, you match their columns to what the app needs. You can pick
        several files with the same columns (for example one per month); they are uploaded one after another, in
        file-name order.
        {saved && " Your saved matching for this type is applied automatically."}
      </p>

      <FileDropzone onFilesSelected={handleFilesSelected} disabled={uploading} label={dropLabel} />

      {preview && (
        <ColumnMatcher
          key={files.map((f) => f.name + f.lastModified).join("|")}
          type={tab.key}
          fileName={files.length > 1 ? `${files[0].name} (and ${files.length - 1} more)` : files[0].name}
          preview={preview}
          mapping={mapping}
          onMappingChange={setMapping}
          dateFormat={dateFormat}
          onDateFormatChange={setDateFormat}
          remember={remember}
          onRememberChange={setRemember}
          disabled={uploading}
        />
      )}

      {uploading && (
        <div className="mt-4">
          <div className="h-2 w-full overflow-hidden rounded-full bg-surface-card">
            <div className="h-full bg-ink transition-all" style={{ width: `${progress}%` }} />
          </div>
          <p className="mt-1.5 text-xs text-muted">
            Uploading
            {multi && ` file ${statuses.findIndex((s) => s.state === "uploading") + 1} of ${statuses.length}`}
            ... {progress}%
          </p>
        </div>
      )}

      <div className="mt-4 flex justify-end gap-2">
        {files.length > 0 && !uploading && (
          <Button variant="secondary" onClick={reset}>
            Cancel
          </Button>
        )}
        <Button onClick={handleUpload} disabled={!preview || missing.length > 0} loading={uploading}>
          Upload {files.length > 1 ? `${files.length} files` : tab.label.toLowerCase()}
        </Button>
      </div>

      {error && (
        <p className="mt-4 rounded-md bg-red-50 px-3 py-2 text-sm text-danger" role="alert">
          {error}
        </p>
      )}

      {multi && (
        <ul className="mt-4 divide-y divide-hairline-soft rounded-md border border-hairline text-sm">
          {statuses.map((s) => (
            <li key={s.name} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2">
              <span className="text-ink">{s.name}</span>
              <span
                className={
                  s.state === "failed" ? "text-danger" : s.state === "done" ? "text-muted" : "text-muted-soft"
                }
              >
                {s.state === "waiting" && "Waiting"}
                {s.state === "uploading" && "Uploading..."}
                {s.state === "done" &&
                  `${s.result.totalProcessed} imported${s.result.totalSkipped ? `, ${s.result.totalSkipped} skipped` : ""}`}
                {s.state === "failed" && s.error}
              </span>
            </li>
          ))}
        </ul>
      )}

      {finished.length > 0 && (
        <div className="mt-5 rounded-md border border-hairline p-4">
          <div className="flex flex-wrap gap-6 text-sm">
            <span className="text-ink">
              <strong className="font-semibold">{totals.processed}</strong> rows imported
            </span>
            <span className={totals.skipped > 0 ? "text-amber-700" : "text-muted"}>
              <strong className="font-semibold">{totals.skipped}</strong> rows skipped
            </span>
          </div>

          {skippedRows.length > 0 && (
            <div className="mt-4">
              <p className="mb-2 text-xs font-medium uppercase tracking-wide text-muted">Why rows were skipped</p>
              <div className="max-h-56 overflow-y-auto rounded-md border border-hairline-soft">
                <table className="w-full text-left text-xs">
                  <thead className="bg-surface-soft">
                    <tr>
                      {multi && <th className="px-3 py-2 font-medium text-muted">File</th>}
                      <th className="px-3 py-2 font-medium text-muted">Row</th>
                      <th className="px-3 py-2 font-medium text-muted">Reason</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-hairline-soft">
                    {skippedRows.map((row) => (
                      <tr key={`${row.file}:${row.row}`}>
                        {multi && <td className="px-3 py-2 text-muted">{row.file}</td>}
                        <td className="px-3 py-2 text-ink">#{row.row}</td>
                        <td className="px-3 py-2 text-muted">{row.errors.join(", ")}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              {truncated && (
                <p className="mt-2 text-xs text-muted-soft">Showing the first 50 skipped rows of each file.</p>
              )}
            </div>
          )}
        </div>
      )}
    </Card>
  );
}

export default function UploadCsv() {
  const [activeTab, setActiveTab] = useState(TABS[0].key);
  const [savedMappings, setSavedMappings] = useState({});
  const [historyKey, setHistoryKey] = useState(0);
  const tab = TABS.find((t) => t.key === activeTab);

  useEffect(() => {
    getColumnMappings().then(setSavedMappings).catch(() => {});
  }, []);

  return (
    <div className="flex flex-col gap-6">
      <div>
        <h1 className="font-display text-2xl text-ink">Upload data</h1>
        <p className="mt-1 text-sm text-muted">
          Upload in this order: stores, products, all inventory batches, then sales (oldest month first). Later
          uploads use the SKUs, store codes and batches already on file, and each sale takes stock from the batches
          on the shelf that day.
        </p>
      </div>

      <div className="flex w-fit flex-wrap gap-1 rounded-full bg-surface-soft p-1.5">
        {TABS.map((t) => (
          <button
            key={t.key}
            onClick={() => setActiveTab(t.key)}
            className={`rounded-full px-4 py-2 text-sm font-medium transition-colors ${
              activeTab === t.key ? "bg-canvas text-ink shadow-soft" : "text-muted hover:text-ink"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      <UploadPanel
        key={tab.key}
        tab={tab}
        saved={savedMappings[tab.key]}
        onSaved={(type, value) => setSavedMappings((prev) => ({ ...prev, [type]: value }))}
        onUploaded={() => setHistoryKey((k) => k + 1)}
      />

      <UploadHistory key={`history-${tab.key}`} type={tab.key} label={tab.label} refreshKey={historyKey} />
    </div>
  );
}
