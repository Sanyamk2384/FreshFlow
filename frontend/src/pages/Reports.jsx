import { useCallback, useEffect, useState } from "react";
import { listStores } from "../api/stores.js";
import {
  createDailyReport,
  downloadReportPdf,
  getLatestReport,
  getReport,
  listReports,
  markSuggestion,
} from "../api/reports.js";
import { extractErrorMessage } from "../api/client.js";
import Card from "../components/Card.jsx";
import { ActionCards, ListTable } from "../components/ActionLists.jsx";
import Button from "../components/Button.jsx";
import Select from "../components/Select.jsx";
import Spinner from "../components/Spinner.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";
import { formatCurrency, formatDate } from "../utils/format.js";

// The daily report: suggestions only. Nothing here changes a price or places an
// order; the owner decides and marks each suggestion Done or Skipped, and later
// reports check how it turned out.

const todayUtc = () => new Date().toISOString().slice(0, 10);
const dayOf = (value) => (value ? String(value).slice(0, 10) : null);

function StoreLists({ store, onMark }) {
  if (!store.tables) {
    return <EmptyState title="Made by an older version" description="Make the report again to see it as tables." />;
  }
  const tables = store.tables.filter((t) => t.count);
  return (
    <div className="flex flex-col gap-4">
      {store.dataSteps?.length > 0 && (
        <Card>
          <h3 className="font-display text-base text-ink">Before you start</h3>
          <ul className="mt-2 flex flex-col gap-2 text-sm">
            {store.dataSteps.map((s) => (
              <li key={s.key}>
                <span className="font-medium text-ink">{s.title}.</span> <span className="text-body">{s.reason}</span>
              </li>
            ))}
          </ul>
        </Card>
      )}
      {tables.length === 0 && <EmptyState title="Nothing to do today" description="No batch needs action and no order is due." />}
      {tables.map((t) => (
        <Card key={t.key}>
          <div id={`list-${t.key}`} className="scroll-mt-6">
            <h3 className="font-display text-base text-ink">
              {t.title} <span className="text-sm text-muted">({t.count})</span>
            </h3>
            <p className="mb-3 text-sm text-muted">{t.about}</p>
            <ListTable table={t} onMark={onMark} />
          </div>
        </Card>
      ))}
    </div>
  );
}

export default function Reports() {
  const [stores, setStores] = useState([]);
  const [storeId, setStoreId] = useState("");
  const [state, setState] = useState({ loading: true, error: null, report: null });
  const [history, setHistory] = useState([]);
  const [activeStore, setActiveStore] = useState(0);
  const [making, setMaking] = useState(false);
  const [makeError, setMakeError] = useState(null);
  const [downloading, setDownloading] = useState(false);

  useEffect(() => {
    listStores({ limit: 100 })
      .then((r) => setStores(r.stores || []))
      .catch(() => setStores([]));
  }, []);

  const load = useCallback(async () => {
    setState((s) => ({ ...s, loading: true, error: null }));
    try {
      const [report, list] = await Promise.all([getLatestReport(storeId), listReports(storeId)]);
      setState({ loading: false, error: null, report });
      setHistory(list.reports || []);
      setActiveStore(0);
      return report;
    } catch (error) {
      setState({ loading: false, error: extractErrorMessage(error), report: null });
      return undefined;
    }
  }, [storeId]);

  const make = useCallback(async () => {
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
  }, [storeId, load]);

  // Opening the page on a new day makes that day's report.
  useEffect(() => {
    let cancelled = false;
    load().then((report) => {
      // undefined = it could not load; null = no report yet
      if (!cancelled && report !== undefined && dayOf(report?.reportDate) !== todayUtc()) make();
    });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [storeId]);

  const openReport = async (id) => {
    setState((s) => ({ ...s, loading: true }));
    try {
      setState({ loading: false, error: null, report: await getReport(id) });
      setActiveStore(0);
    } catch (error) {
      setState({ loading: false, error: extractErrorMessage(error), report: null });
    }
  };

  const onMark = async (item, status) => {
    await markSuggestion(item._id, status);
    setState((s) => {
      const report = structuredClone(s.report);
      for (const store of report.stores) {
        for (const t of store.tables || []) for (const entry of t.items) if (entry._id === item._id) entry.userStatus = status;
      }
      return { ...s, report };
    });
  };

  const report = state.report;
  const head = report?.headline;
  const store = report?.stores?.[activeStore];
  const isToday = dayOf(report?.reportDate) === todayUtc();
  const outcomes = report?.outcomes;
  // A card (or the dashboard's link, as #key) jumps to that list.
  const jumpTo = (key) => document.getElementById(`list-${key}`)?.scrollIntoView({ behavior: "smooth" });
  const storeCount = (s) => (s.tables || []).filter((t) => t.key !== "pause").reduce((n, t) => n + t.count, 0);
  useEffect(() => {
    const key = window.location.hash.slice(1);
    if (report && key) setTimeout(() => jumpTo(key), 100);
  }, [report]);

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-4 lg:flex-row lg:items-end lg:justify-between">
        <div className="min-w-0">
          <h1 className="font-display text-2xl text-ink">Daily report</h1>
          <p className="mt-1 text-sm text-muted">
            Suggestions only: nothing changes in your store unless you do it.
          </p>
        </div>
        <div className="flex shrink-0 flex-wrap items-end gap-3">
          <div className="w-48">
            <Select value={storeId} onChange={(e) => setStoreId(e.target.value)} aria-label="Report for">
              <option value="">All stores</option>
              {stores.map((s) => (
                <option key={s._id} value={s._id}>
                  {s.name}
                </option>
              ))}
            </Select>
          </div>
          <Button variant="secondary" onClick={make} loading={making}>
            {making ? "Making report..." : isToday ? "Make again" : "Make today's report"}
          </Button>
          <Button
            disabled={!report || downloading}
            loading={downloading}
            onClick={async () => {
              setDownloading(true);
              try {
                await downloadReportPdf(report._id);
              } catch (error) {
                setMakeError(extractErrorMessage(error, "Could not download the PDF."));
              } finally {
                setDownloading(false);
              }
            }}
          >
            Download PDF
          </Button>
        </div>
      </div>

      {makeError && (
        <p className="rounded-md bg-red-50 px-3 py-2 text-sm text-danger" role="alert">
          {makeError}
        </p>
      )}

      {state.loading && !report ? (
        <Spinner label="Loading the report..." />
      ) : state.error ? (
        <ErrorState message={state.error} onRetry={load} />
      ) : !report ? (
        making ? (
          <Spinner label="Making the first report..." />
        ) : (
          <EmptyState
            title="No report yet"
            description="Upload stores, products, inventory and sales first, then make the report."
            action={<Button onClick={make}>Make today&apos;s report</Button>}
          />
        )
      ) : (
        <>
          {!isToday && (
            <p className="rounded-md bg-amber-50 px-3 py-2 text-sm text-amber-700" role="status">
              This report is from {formatDate(report.reportDate)}.
            </p>
          )}
          <Card>
            <p className="text-xs uppercase tracking-wide text-muted">
              {formatDate(report.reportDate)} - sales data up to {formatDate(report.dataThrough)}
            </p>
            <p className="mt-2 text-base text-ink">{head.text}</p>
          </Card>

          <ActionCards report={report} onSelect={jumpTo} />

          {report.stores.length > 1 && (
            <div className="flex flex-wrap gap-2">
              {report.stores.map((s, i) => (
                <button
                  key={s.storeId}
                  onClick={() => setActiveStore(i)}
                  className={`rounded-full border px-3 py-1 text-xs font-medium ${
                    i === activeStore ? "border-ink bg-ink text-canvas" : "border-hairline text-muted hover:text-ink"
                  }`}
                >
                  {s.name} ({storeCount(s)})
                </button>
              ))}
            </div>
          )}

          {store && <StoreLists store={store} onMark={onMark} />}

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <Card>
              <h3 className="font-display text-base text-ink">What changed</h3>
              {report.changes?.length ? (
                <ul className="mt-2 list-disc pl-5 text-sm text-body">
                  {report.changes.map((c, i) => (
                    <li key={i}>{c.text}</li>
                  ))}
                </ul>
              ) : (
                <p className="mt-2 text-sm text-muted">Nothing notable since the last report.</p>
              )}
            </Card>
            <Card>
              <h3 className="font-display text-base text-ink">How earlier suggestions turned out</h3>
              {outcomes?.checked ? (
                <>
                  <p className="mt-1 text-sm text-body">
                    {outcomes.checked} checked: {outcomes.followed} followed, {outcomes.skipped} not. Followed ones saved about{" "}
                    {formatCurrency(outcomes.saved)}
                    {outcomes.missed ? `; not following cost about ${formatCurrency(outcomes.missed)}` : ""}.
                  </p>
                  <ul className="mt-2 text-sm text-body">
                    {outcomes.items.slice(0, 8).map((o) => (
                      <li key={o.suggestionId} className="border-b border-hairline py-1.5 last:border-0">
                        <span className="font-medium text-ink">{o.title}</span>
                        <span className="text-muted"> ({formatDate(o.suggestedOn)})</span>: {o.text}
                      </li>
                    ))}
                  </ul>
                </>
              ) : (
                <p className="mt-2 text-sm text-muted">Checked once later sales are uploaded.</p>
              )}
            </Card>
          </div>

          {history.length > 1 && (
            <Card>
              <h3 className="font-display text-base text-ink">Earlier reports</h3>
              <ul className="mt-2 text-sm">
                {history.map((h) => (
                  <li key={h._id} className="flex items-center justify-between gap-3 border-b border-hairline py-2 last:border-0">
                    <button className="text-left text-ink hover:underline" onClick={() => openReport(h._id)}>
                      <span className="font-medium">{formatDate(h.reportDate)}</span>
                      <span className="text-muted"> - {(h.headline?.actions ?? 0) + (h.headline?.orders ?? 0)} things to do</span>
                    </button>
                    <Button size="sm" variant="ghost" onClick={() => downloadReportPdf(h._id)}>
                      PDF
                    </Button>
                  </li>
                ))}
              </ul>
            </Card>
          )}
        </>
      )}
    </div>
  );
}
