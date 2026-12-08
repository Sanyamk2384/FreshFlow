import { useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { listStores } from "../api/stores.js";
import { createDailyReport, getLatestReport } from "../api/reports.js";
import { extractErrorMessage } from "../api/client.js";
import Card from "../components/Card.jsx";
import StatCard from "../components/StatCard.jsx";
import Badge from "../components/Badge.jsx";
import Button from "../components/Button.jsx";
import Select from "../components/Select.jsx";
import Spinner from "../components/Spinner.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";
import LineChart from "../components/LineChart.jsx";
import { formatCurrency, formatDate } from "../utils/format.js";

// At a glance, from the latest daily report. Everything in detail is on the
// Daily report page.

const TOP = 5;
const SURE_TONE = { High: "success", Medium: "warning", Low: "danger" };
const shortDay = (iso) =>
  new Date(`${iso}T00:00:00Z`).toLocaleDateString("en-IN", { day: "2-digit", month: "short", timeZone: "UTC" });
const compact = (v) =>
  v >= 1e5 ? `₹${(v / 1e5).toFixed(1)}L` : v >= 1e3 ? `₹${(v / 1e3).toFixed(0)}k` : `₹${Math.round(v)}`;

export default function Dashboard() {
  const [stores, setStores] = useState([]);
  const [storeId, setStoreId] = useState("");
  const [state, setState] = useState({ loading: true, error: null, report: null });
  const [making, setMaking] = useState(false);
  const [makeError, setMakeError] = useState(null);

  useEffect(() => {
    listStores({ limit: 100 })
      .then((r) => setStores(r.stores || []))
      .catch(() => setStores([]));
  }, []);

  const load = useCallback(async () => {
    setState((s) => ({ ...s, loading: true, error: null }));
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

  const report = state.report;
  const head = report?.headline;

  // The most urgent batch actions across the stores in view (data steps first).
  const top = useMemo(() => {
    if (!report) return [];
    const items = report.stores.flatMap((s) =>
      [...(s.sections.data || []), ...(s.sections.actions || [])].map((item) => ({ ...item, storeName: s.name })),
    );
    return items.filter((i) => !i.userStatus).slice(0, TOP);
  }, [report]);
  const openActions = report
    ? report.stores.reduce((n, s) => n + (s.sections.actions || []).filter((i) => !i.userStatus).length, 0)
    : 0;

  const chart = report?.charts?.dailyRevenue;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="font-display text-2xl text-ink">Dashboard</h1>
          {report && (
            <p className="mt-1 text-sm text-muted">
              From the report of {formatDate(report.reportDate)} - sales up to {formatDate(report.dataThrough)}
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
          description="Upload your stores, products, deliveries and sales, then make the first report."
          action={
            <Button onClick={make} loading={making}>
              {making ? "Making report..." : "Make today's report"}
            </Button>
          }
        />
      ) : (
        <>
          <Card>
            <p className="text-base text-ink">{head.text}</p>
          </Card>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <StatCard
              label="Sales, last day"
              value={formatCurrency(head.salesLastDay)}
              hint={head.usualForThatDay ? `usual ${formatCurrency(head.usualForThatDay)}` : undefined}
            />
            <StatCard
              label="Waste, last 7 days"
              value={formatCurrency(head.waste7)}
              hint={head.wastePrev7 != null ? `week before ${formatCurrency(head.wastePrev7)}` : "at cost"}
              tone="warning"
            />
            <StatCard label="Likely to expire unsold" value={formatCurrency(head.atRisk)} hint="at cost" tone="danger" />
            <StatCard label="To do today" value={`${openActions} + ${head.orders}`} hint="batch actions + orders" />
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-5">
            <Card className="lg:col-span-3">
              <div className="mb-2 flex items-center justify-between">
                <h2 className="font-display text-lg text-ink">Do first</h2>
                <Link to="/reports" className="text-xs text-muted underline hover:text-ink">
                  All {openActions} actions and {head.orders} orders
                </Link>
              </div>
              {top.length ? (
                <ul>
                  {top.map((item) => (
                    <li key={item._id || item.key} className="flex items-start justify-between gap-3 border-b border-hairline py-2.5 last:border-0">
                      <div className="min-w-0">
                        <p className="text-sm font-medium text-ink">{item.title}</p>
                        {report.stores.length > 1 && <p className="text-xs text-muted">{item.storeName}</p>}
                      </div>
                      <Badge tone={SURE_TONE[item.confidence] || "neutral"}>{item.confidence}</Badge>
                    </li>
                  ))}
                </ul>
              ) : (
                <p className="text-sm text-muted">Nothing urgent on the shelf.</p>
              )}
            </Card>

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
              {report.outcomes?.checked > 0 && (
                <p className="mt-4 border-t border-hairline pt-3 text-sm text-body">
                  Earlier suggestions: {report.outcomes.followed} of {report.outcomes.checked} followed, saving about{" "}
                  {formatCurrency(report.outcomes.saved)}.
                </p>
              )}
            </Card>
          </div>

          {chart?.series?.length > 0 && (
            <Card>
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
        </>
      )}
    </div>
  );
}
