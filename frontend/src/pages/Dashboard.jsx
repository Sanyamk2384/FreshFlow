import { useCallback, useEffect, useMemo, useState } from "react";
import { getLatestRiskReport, generateRiskReport } from "../api/riskReport.js";
import { getLatestInventoryAnalysis, generateInventoryAnalysis } from "../api/inventoryAnalysis.js";
import { generatePrediction, getLatestPrediction } from "../api/predict.js";
import { listStores } from "../api/stores.js";
import { extractErrorMessage } from "../api/client.js";
import Card from "../components/Card.jsx";
import StatCard from "../components/StatCard.jsx";
import Badge from "../components/Badge.jsx";
import Button from "../components/Button.jsx";
import Select from "../components/Select.jsx";
import Spinner from "../components/Spinner.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";
import Table from "../components/Table.jsx";
import Pagination from "../components/Pagination.jsx";
import GroupedBarChart from "../components/GroupedBarChart.jsx";
import { formatCurrency, formatDate, formatNumber } from "../utils/format.js";
import { RISK_TONE, RISK_LABEL, INVENTORY_STATUS_TONE, INVENTORY_STATUS_LABEL } from "../utils/risk.js";

const isNotFound = (error) => error?.response?.status === 404;
const PAGE_SIZE = 20;

const qty = (value, unit) => {
  const n = Math.round((Number(value) || 0) * 10) / 10;
  return `${formatNumber(n)}${unit && unit !== "pcs" ? ` ${unit}` : ""}`;
};
const pct = (value) => (value == null ? "-" : `${Math.round(value * 100)}%`);
const sellingDaysLabel = (days) => (days <= 0 ? "Expired" : days === 1 ? "Last day" : `${days} days`);

function AccuracyCard({ prediction }) {
  const metrics = prediction?.metrics;
  if (!metrics?.model) {
    return <StatCard label="Forecast error (weekly)" value="-" hint="Shown after a forecast with enough history" />;
  }
  const baseline = metrics.baselines?.last28DayAverage;
  const bias = metrics.model.bias;
  return (
    <StatCard
      label="Forecast error (weekly)"
      value={`±${pct(metrics.model.weeklyWape)}`}
      hint={`Last ${metrics.holdoutDays} days hidden and re-forecast. Plain 4-week average: ±${pct(
        baseline?.weeklyWape,
      )}. Bias ${bias >= 0 ? "+" : ""}${pct(bias)}.`}
    />
  );
}

export default function Dashboard() {
  const [stores, setStores] = useState([]);
  const [storeId, setStoreId] = useState("");
  const [prediction, setPrediction] = useState(null);
  const [view, setView] = useState("act"); // act | expired
  const [page, setPage] = useState(1);

  const [riskState, setRiskState] = useState({ loading: true, error: null, notFound: false, data: null });
  const [inventoryState, setInventoryState] = useState({ loading: true, error: null, notFound: false, data: null });

  const [generating, setGenerating] = useState(false);
  const [generateStep, setGenerateStep] = useState("");
  const [generateError, setGenerateError] = useState("");

  useEffect(() => {
    listStores({ limit: 100 }).then((res) => setStores(res.stores || [])).catch(() => {});
  }, []);

  const loadReports = useCallback((selectedStoreId) => {
    getLatestPrediction(selectedStoreId || undefined)
      .then(setPrediction)
      .catch(() => setPrediction(null));

    setRiskState((s) => ({ ...s, loading: true, error: null, notFound: false }));
    getLatestRiskReport(selectedStoreId || undefined)
      .then((data) => setRiskState({ loading: false, error: null, notFound: false, data }))
      .catch((error) => {
        if (isNotFound(error)) setRiskState({ loading: false, error: null, notFound: true, data: null });
        else setRiskState({ loading: false, error: extractErrorMessage(error), notFound: false, data: null });
      });

    setInventoryState((s) => ({ ...s, loading: true, error: null, notFound: false }));
    getLatestInventoryAnalysis(selectedStoreId || undefined)
      .then((data) => setInventoryState({ loading: false, error: null, notFound: false, data }))
      .catch((error) => {
        if (isNotFound(error)) setInventoryState({ loading: false, error: null, notFound: true, data: null });
        else setInventoryState({ loading: false, error: extractErrorMessage(error), notFound: false, data: null });
      });
  }, []);

  useEffect(() => {
    loadReports(storeId);
    setPage(1);
  }, [storeId, loadReports]);

  const handleGenerate = async () => {
    setGenerating(true);
    setGenerateError("");
    try {
      setGenerateStep("Forecasting daily sales (about 30 s)...");
      await generatePrediction({ storeId: storeId || undefined, forecastDays: 30 });

      setGenerateStep("Projecting each batch against the forecast...");
      await generateRiskReport(storeId || undefined);

      setGenerateStep("Comparing stock with forecast demand...");
      await generateInventoryAnalysis(storeId || undefined);

      loadReports(storeId);
    } catch (error) {
      setGenerateError(extractErrorMessage(error, "Could not generate a new forecast."));
    } finally {
      setGenerating(false);
      setGenerateStep("");
    }
  };

  const report = riskState.data;
  const allRisk = useMemo(() => report?.highRiskBatches || [], [report]);
  const actNow = useMemo(() => allRisk.filter((b) => b.riskLevel !== "CRITICAL_EXPIRED"), [allRisk]);
  const expired = useMemo(() => allRisk.filter((b) => b.riskLevel === "CRITICAL_EXPIRED"), [allRisk]);
  const rows = view === "act" ? actNow : expired;
  const pages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const currentPage = Math.min(page, pages);
  const pageRows = rows.slice((currentPage - 1) * PAGE_SIZE, currentPage * PAGE_SIZE);
  // Reports made before the forecast-based version don't have these fields.
  const legacyReport = report && report.totalWasteValueAtRisk === undefined;

  // Products that need attention first, then the biggest sellers.
  const statuses = useMemo(() => {
    const order = { OUT_OF_STOCK: 0, UNDERSTOCKED: 1, OVERSTOCKED: 2, ADEQUATE: 3 };
    return [...(inventoryState.data?.productStatuses || [])].sort(
      (a, b) => order[a.status] - order[b.status] || b.dailyAverageQuantity - a.dailyAverageQuantity,
    );
  }, [inventoryState.data]);

  const chartData = useMemo(
    () =>
      statuses.slice(0, 8).map((s) => ({
        label: s.name,
        stock: s.currentStock,
        predicted: Number(((s.dailyAverageQuantity || 0) * (s.targetCoverDays || 30)).toFixed(1)),
      })),
    [statuses],
  );

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="font-display text-2xl text-ink">Dashboard</h1>
          <p className="mt-1 text-sm text-muted">What the sales forecast says needs action today.</p>
        </div>
        <div className="flex items-end gap-3">
          <div className="w-48">
            <Select value={storeId} onChange={(e) => setStoreId(e.target.value)} aria-label="Filter by store">
              <option value="">All stores</option>
              {stores.map((s) => (
                <option key={s._id} value={s._id}>
                  {s.name}
                </option>
              ))}
            </Select>
          </div>
          <Button onClick={handleGenerate} loading={generating}>
            {generating ? generateStep || "Generating..." : "Run forecast"}
          </Button>
        </div>
      </div>

      {generateError && (
        <p className="rounded-md bg-red-50 px-3 py-2 text-sm text-danger" role="alert">
          {generateError}
        </p>
      )}
      {legacyReport && (
        <p className="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-700" role="status">
          This report was made by the old shelf-life rules. Run the forecast to get predictions from sales.
        </p>
      )}

      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard
          label="Predicted waste if nothing changes"
          value={formatCurrency(report?.totalWasteValueAtRisk)}
          hint={`${formatNumber(actNow.length)} batches forecast not to sell before expiry (cost price)`}
          tone="danger"
        />
        <StatCard
          label="Avoidable with the actions below"
          value={formatCurrency(report?.totalWasteValueAvoidable)}
          hint="Using sales lifts learned from your past discounts"
          tone="success"
        />
        <StatCard
          label="Expired, still on the shelf"
          value={formatCurrency(report?.expiredStockValue)}
          hint={`${formatNumber(expired.length)} batches to remove (expired in the last 7 days)`}
          tone="warning"
        />
        <AccuracyCard prediction={prediction} />
      </div>

      {prediction && (
        <p className="-mt-2 text-xs text-muted">
          Daily sales forecast for every product in every store from {formatDate(prediction.forecastStartDate)}, learned
          from {formatNumber(prediction.trainingDays)} days of sales
          {prediction.runSeconds ? ` (took ${prediction.runSeconds} s)` : ""}.
        </p>
      )}

      <Card>
        <div className="mb-4 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <h2 className="font-display text-lg text-ink">Batches that won&apos;t sell in time</h2>
            <p className="text-xs text-muted">Each batch played forward against the sales forecast, soonest expiry first.</p>
          </div>
          <div className="flex items-center gap-2">
            {[
              ["act", `Act now (${actNow.length})`],
              ["expired", `Expired (${expired.length})`],
            ].map(([value, label]) => (
              <button
                key={value}
                onClick={() => {
                  setView(value);
                  setPage(1);
                }}
                className={`rounded-full border px-3 py-1 text-xs font-medium ${
                  view === value ? "border-ink bg-ink text-canvas" : "border-hairline text-muted hover:text-ink"
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        {riskState.loading ? (
          <Spinner label="Loading at-risk batches..." />
        ) : riskState.error ? (
          <ErrorState message={riskState.error} onRetry={() => loadReports(storeId)} />
        ) : riskState.notFound || !report ? (
          <EmptyState
            title="No forecast yet"
            description="Upload sales and inventory data, then run a forecast to see which batches need action."
            action={
              <Button variant="secondary" size="sm" onClick={handleGenerate} loading={generating}>
                Run forecast now
              </Button>
            }
          />
        ) : rows.length === 0 ? (
          <EmptyState
            title={view === "act" ? "Everything on the shelf is forecast to sell in time" : "No expired stock on the shelf"}
            description="Run the forecast again after new sales or deliveries."
          />
        ) : (
          <>
            <Table
              columns={
                view === "act"
                  ? ["Product", "Batch", "Qty left", "Selling days", "Forecast unsold", "Risk", "Recommended action"]
                  : ["Product", "Batch", "Qty left", "Expired on", "Value (cost)", "Action"]
              }
            >
              {pageRows.map((batch) => (
                <tr key={`${batch.batchId}-${batch.storeId}`}>
                  <td className="px-4 py-3">
                    <div className="font-medium text-ink">{batch.name}</div>
                    {batch.storeName && !storeId && <div className="text-xs text-muted">{batch.storeName}</div>}
                  </td>
                  <td className="px-4 py-3 font-mono text-xs text-muted">{batch.batchId}</td>
                  <td className="px-4 py-3">{qty(batch.quantityRemaining, batch.unit)}</td>
                  {view === "act" ? (
                    <>
                      <td className="px-4 py-3">{sellingDaysLabel(batch.daysToExpire)}</td>
                      <td className="px-4 py-3">
                        <div>{qty(batch.predictedUnsoldQuantity, batch.unit)}</div>
                        <div className="text-xs text-muted">{formatCurrency(batch.wasteValueAtRisk)}</div>
                      </td>
                      <td className="px-4 py-3">
                        <Badge tone={RISK_TONE[batch.riskLevel]}>{RISK_LABEL[batch.riskLevel]}</Badge>
                      </td>
                      <td className="px-4 py-3 text-ink">
                        <div>{batch.recommendedAction}</div>
                        {batch.wasteValueAvoided > 0 && (
                          <div className="text-xs text-emerald-700">
                            Saves {formatCurrency(batch.wasteValueAvoided)}
                            {batch.unsoldAfterDiscount > 0 && `, ${qty(batch.unsoldAfterDiscount, batch.unit)} still left`}
                          </div>
                        )}
                      </td>
                    </>
                  ) : (
                    <>
                      <td className="px-4 py-3 text-muted">{formatDate(batch.expirationDate)}</td>
                      <td className="px-4 py-3">{formatCurrency(batch.wasteValueAtRisk)}</td>
                      <td className="px-4 py-3 text-ink">{batch.recommendedAction}</td>
                    </>
                  )}
                </tr>
              ))}
            </Table>
            <Pagination page={currentPage} pages={pages} onPageChange={setPage} />
          </>
        )}
      </Card>

      <Card>
        <div className="mb-4 flex items-center justify-between">
          <div>
            <h2 className="font-display text-lg text-ink">Stock vs forecast demand</h2>
            <p className="text-xs text-muted">
              Products needing attention first. Days shown = how long the stock lasts at forecast sales.
            </p>
          </div>
          {inventoryState.data && (
            <span className="text-xs text-muted">Generated {formatDate(inventoryState.data.generatedAt)}</span>
          )}
        </div>

        {inventoryState.loading ? (
          <Spinner label="Loading inventory analysis..." />
        ) : inventoryState.error ? (
          <ErrorState message={inventoryState.error} onRetry={() => loadReports(storeId)} />
        ) : inventoryState.notFound || !chartData.length ? (
          <EmptyState title="No inventory analysis yet" description="Run a forecast to compare stock levels against predicted demand." />
        ) : (
          <>
            <GroupedBarChart
              data={chartData}
              seriesA={{ key: "stock", label: "Current stock", color: "#111111" }}
              seriesB={{ key: "predicted", label: "Forecast sales over the days of stock it should hold", color: "#3b82f6" }}
            />
            <div className="mt-6 grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
              {statuses.slice(0, 8).map((p) => (
                <div
                  key={p.productId}
                  className="flex items-center justify-between gap-2 rounded-md bg-surface-soft px-3 py-2"
                  title={p.suggestedAction}
                >
                  <span className="truncate text-xs font-medium text-ink">
                    {p.name}
                    {p.daysOfSupply != null && <span className="ml-1 font-normal text-muted">{p.daysOfSupply}d</span>}
                  </span>
                  <Badge tone={INVENTORY_STATUS_TONE[p.status]}>{INVENTORY_STATUS_LABEL[p.status]}</Badge>
                </div>
              ))}
            </div>
          </>
        )}
      </Card>
    </div>
  );
}
