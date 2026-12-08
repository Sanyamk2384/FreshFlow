import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { listStores } from "../api/stores.js";
import { getInventorySummary } from "../api/inventory.js";
import { createDailyReport, getLatestReport, markSuggestion } from "../api/reports.js";
import { extractErrorMessage } from "../api/client.js";
import Card from "../components/Card.jsx";
import Button from "../components/Button.jsx";
import Select from "../components/Select.jsx";
import Spinner from "../components/Spinner.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";
import LineChart from "../components/LineChart.jsx";
import { ActionCards, ListTable, mergedList } from "../components/ActionLists.jsx";
import { formatDate } from "../utils/format.js";

// At a glance, from the latest daily report. Everything in full is on the
// Daily report page.

const PREVIEW_ROWS = 8;
const shortDay = (iso) =>
  new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-IN", { day: "2-digit", month: "short", timeZone: "UTC" });
const compact = (v) =>
  v >= 1e5 ? `₹${(v / 1e5).toFixed(1)}L` : v >= 1e3 ? `₹${(v / 1e3).toFixed(0)}k` : `₹${Math.round(v)}`;

export default function Dashboard() {
  const [stores, setStores] = useState([]);
  const [storeId, setStoreId] = useState("");
  const [state, setState] = useState({ loading: true, error: null, report: null });
  const [stock, setStock] = useState(null);
  const [list, setList] = useState("restock");
  const [making, setMaking] = useState(false);
  const [makeError, setMakeError] = useState(null);

  useEffect(() => {
    listStores({ limit: 100 })
      .then((r) => setStores(r.stores || []))
      .catch(() => setStores([]));
  }, []);

  const load = useCallback(async () => {
    setState((s) => ({ ...s, loading: true, error: null }));
    getInventorySummary(storeId ? { storeId } : {})
      .then((r) => setStock(r.onShelfStock))
      .catch(() => setStock(null));
    try {
      setState({ loading: false, error: null, report: await getLatestReport(storeId) });
    } catch (error) {
      setState({ loading: false, error: extractErrorMessage(error), report: null });
    }
  }, [storeId]);

  useEffect(() => {
    load();
  }, [load]);

  const make = async () => {
    setMaking(true);
    setMakeError(null);
    try {
      await createDailyReport(storeId);
      await load();
    } catch (error) {
      setMakeError(extractErrorMessage(error, "Could not make the report."));
    } finally {
      setMaking(false);
    }
  };

  const onMark = async (item, status) => {
    await markSuggestion(item._id, status);
    setState((s) => {
      const report = structuredClone(s.report);
      for (const st of report.stores) {
        for (const t of st.tables || []) for (const entry of t.items) if (entry._id === item._id) entry.userStatus = status;
      }
      return { ...s, report };
    });
  };

  const report = state.report;
  const table = mergedList(report, list);
  const chart = report?.charts?.dailyRevenue;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="font-display text-2xl text-ink">Dashboard</h1>
          {report && (
            <p className="mt-1 text-sm text-muted">
              {formatDate(report.reportDate)} - sales up to {formatDate(report.dataThrough)}
            </p>
          )}
        </div>
        <div className="flex items-end gap-3">
          <div className="w-48">
            <Select value={storeId} onChange={(e) => setStoreId(e.target.value)} aria-label="Store">
              <option value="">All stores</option>
              {stores.map((s) => (
                <option key={s._id} value={s._id}>
                  {s.name}
                </option>
              ))}
            </Select>
          </div>
          <Link to="/reports">
            <Button variant="secondary">Open daily report</Button>
          </Link>
        </div>
      </div>

      {makeError && (
        <p className="rounded-md bg-red-50 px-3 py-2 text-sm text-danger" role="alert">
          {makeError}
        </p>
      )}

      {state.loading && !report ? (
        <Spinner label="Loading..." />
      ) : state.error ? (
        <ErrorState message={state.error} onRetry={load} />
      ) : !report ? (
        <EmptyState
          title="No report yet"
          description="Upload your data, then make the first report."
          action={
            <Button onClick={make} loading={making}>
              {making ? "Making report..." : "Make today's report"}
            </Button>
          }
        />
      ) : (
        <>
          <p className="text-base text-ink">{report.headline.text}</p>

          <ActionCards report={report} stock={stock} active={list} onSelect={setList} />

          {report.stores.some((s) => s.tables) ? (
            <Card>
              <div className="mb-3 flex flex-col gap-1 sm:flex-row sm:items-baseline sm:justify-between">
                <h2 className="font-display text-lg text-ink">{table?.title}</h2>
                <Link to={`/reports#${list}`} className="text-xs text-muted underline hover:text-ink">
                  Open in the daily report
                </Link>
              </div>
              {table?.count ? (
                <>
                  <p className="mb-3 text-sm text-muted">{table.about}</p>
                  <ListTable table={table} onMark={onMark} limit={PREVIEW_ROWS} />
                </>
              ) : (
                <p className="text-sm text-muted">Nothing here today.</p>
              )}
            </Card>
          ) : (
            <Card>
              <p className="text-sm text-body">This report was made by an older version.</p>
              <Button className="mt-3" onClick={make} loading={making}>
                {making ? "Making report..." : "Make it again"}
              </Button>
            </Card>
          )}

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-5">
            {chart?.series?.length > 0 && (
              <Card className="lg:col-span-3">
                <h2 className="mb-2 font-display text-lg text-ink">Sales, last 4 weeks</h2>
                <LineChart
                  title="Daily sales for the last 4 weeks"
                  labels={chart.dates}
                  series={chart.series.slice(0, 3).map((s) => ({ name: s.name, values: s.values }))}
                  format={compact}
                  formatLabel={shortDay}
                />
              </Card>
            )}
            <Card className="lg:col-span-2">
              <h2 className="font-display text-lg text-ink">What changed</h2>
              {report.changes?.length ? (
                <ul className="mt-2 flex flex-col gap-2 text-sm text-body">
                  {report.changes.slice(0, 4).map((c, i) => (
                    <li key={i}>{c.text}</li>
                  ))}
                </ul>
              ) : (
                <p className="mt-2 text-sm text-muted">Nothing notable since the last report.</p>
              )}
            </Card>
          </div>
        </>
      )}
    </div>
  );
}
