import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useForm } from "react-hook-form";
import {
  listInventoryBatches,
  listInventoryBatchIds,
  getInventorySummary,
  writeOffExpired,
  createInventoryBatch,
  updateInventoryBatch,
} from "../api/inventory.js";
import { fetchAll } from "../api/fetchAll.js";
import { listStores } from "../api/stores.js";
import { listProducts } from "../api/products.js";
import { extractErrorMessage } from "../api/client.js";
import Card from "../components/Card.jsx";
import Button from "../components/Button.jsx";
import Input from "../components/Input.jsx";
import Select from "../components/Select.jsx";
import Table from "../components/Table.jsx";
import Modal from "../components/Modal.jsx";
import Spinner from "../components/Spinner.jsx";
import EmptyState from "../components/EmptyState.jsx";
import ErrorState from "../components/ErrorState.jsx";
import Badge from "../components/Badge.jsx";
import Checkbox from "../components/Checkbox.jsx";
import SelectionBar from "../components/SelectionBar.jsx";
import ConfirmDeleteModal from "../components/ConfirmDeleteModal.jsx";
import Pagination from "../components/Pagination.jsx";
import StatCard from "../components/StatCard.jsx";
import useSelection from "../hooks/useSelection.js";
import { formatCurrency, formatDate, formatNumber } from "../utils/format.js";

const PAGE_SIZE = 25;

const daysUntil = (dateStr) => {
  const diff = (new Date(dateStr).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 86400000;
  return Math.round(diff);
};

function AddBatchForm({ products, stores, onSubmit, onCancel, submitting, serverError }) {
  const {
    register,
    handleSubmit,
    formState: { errors },
  } = useForm({ defaultValues: { batchId: "", sku: "", storeCode: "", quantityRemaining: 0, initialQuantity: 0, expirationDate: "", receivedDate: "" } });

  return (
    <form onSubmit={handleSubmit(onSubmit)} className="flex flex-col gap-4">
      <Input label="Batch ID" error={errors.batchId?.message} {...register("batchId", { required: "Required" })} />
      <div className="grid grid-cols-2 gap-4">
        <Select label="Product" error={errors.sku?.message} {...register("sku", { required: "Required" })}>
          <option value="">Select a product</option>
          {products.map((p) => (
            <option key={p._id} value={p.sku}>
              {p.name} ({p.sku})
            </option>
          ))}
        </Select>
        <Select label="Store" error={errors.storeCode?.message} {...register("storeCode", { required: "Required" })}>
          <option value="">Select a store</option>
          {stores.map((s) => (
            <option key={s._id} value={s.storeCode}>
              {s.name}
            </option>
          ))}
        </Select>
      </div>
      <div className="grid grid-cols-2 gap-4">
        <Input
          label="Quantity received"
          type="number"
          step="0.001"
          error={errors.initialQuantity?.message}
          {...register("initialQuantity", { required: "Required", valueAsNumber: true, min: 0 })}
        />
        <Input
          label="Quantity remaining"
          type="number"
          step="0.001"
          error={errors.quantityRemaining?.message}
          {...register("quantityRemaining", { required: "Required", valueAsNumber: true, min: 0 })}
        />
      </div>
      <div className="grid grid-cols-2 gap-4">
        <Input
          label="Received date"
          type="date"
          error={errors.receivedDate?.message}
          {...register("receivedDate", { required: "Required" })}
        />
        <Input
          label="Expiry date"
          type="date"
          error={errors.expirationDate?.message}
          {...register("expirationDate", { required: "Required" })}
        />
      </div>

      {serverError && <p className="rounded-md bg-red-50 px-3 py-2 text-sm text-danger">{serverError}</p>}

      <div className="mt-2 flex justify-end gap-3">
        <Button type="button" variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" loading={submitting}>
          Save batch
        </Button>
      </div>
    </form>
  );
}

function EditBatchForm({ batch, onSubmit, onCancel, submitting, serverError }) {
  const {
    register,
    handleSubmit,
    formState: { errors },
  } = useForm({
    defaultValues: {
      quantityRemaining: batch.quantityRemaining,
      initialQuantity: batch.initialQuantity,
      expirationDate: batch.expirationDate?.slice(0, 10),
      receivedDate: batch.receivedDate?.slice(0, 10),
    },
  });

  return (
    <form onSubmit={handleSubmit(onSubmit)} className="flex flex-col gap-4">
      <div className="grid grid-cols-2 gap-4">
        <Input
          label="Quantity received"
          type="number"
          step="0.001"
          error={errors.initialQuantity?.message}
          {...register("initialQuantity", { required: "Required", valueAsNumber: true, min: 0 })}
        />
        <Input
          label="Quantity remaining"
          type="number"
          step="0.001"
          error={errors.quantityRemaining?.message}
          {...register("quantityRemaining", { required: "Required", valueAsNumber: true, min: 0 })}
        />
      </div>
      <div className="grid grid-cols-2 gap-4">
        <Input label="Received date" type="date" error={errors.receivedDate?.message} {...register("receivedDate", { required: "Required" })} />
        <Input label="Expiry date" type="date" error={errors.expirationDate?.message} {...register("expirationDate", { required: "Required" })} />
      </div>

      {serverError && <p className="rounded-md bg-red-50 px-3 py-2 text-sm text-danger">{serverError}</p>}

      <div className="mt-2 flex justify-end gap-3">
        <Button type="button" variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" loading={submitting}>
          Save changes
        </Button>
      </div>
    </form>
  );
}

const STATUS_TABS = [
  { value: "expiringSoon", label: "Expiring soon", hint: "Sell these first. Fresh items lasting a week or less are only re-ordered, never listed here" },
  { value: "onShelf", label: "On shelf", hint: "Stock you can still sell" },
  { value: "expired", label: "Expired", hint: "Still on the shelf after the expiry date: take these off" },
  { value: "soldOut", label: "Sold out", hint: "Nothing left" },
  { value: "writtenOff", label: "Written off", hint: "Expired stock taken off the shelf" },
  { value: "all", label: "All", hint: "Every batch" },
];

// FEFO for stock on the shelf; history views show the most recent first.
const sortFor = (status) =>
  status === "onShelf" || status === "expiringSoon"
    ? { sortField: "expirationDate", sortOrder: "asc" }
    : status === "soldOut"
      ? { sortField: "receivedDate", sortOrder: "desc" }
      : { sortField: "expirationDate", sortOrder: "desc" };

const useDebounced = (value, ms) => {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return debounced;
};

function ExpiryCell({ date, empty }) {
  const days = empty ? null : daysUntil(date);
  return (
    <div className="flex items-center gap-2">
      <span>{formatDate(date)}</span>
      {/* A batch can't be sold on its expiry date: 1 = today is the last day. */}
      {days !== null && days <= 0 && <Badge tone="danger">Expired</Badge>}
      {days === 1 && <Badge tone="danger">Last day</Badge>}
      {days > 1 && days <= 3 && <Badge tone="warning">{days} days</Badge>}
    </div>
  );
}

export default function Inventory() {
  const [state, setState] = useState({ loading: true, error: null, batches: [], total: 0, pages: 1 });
  const [summary, setSummary] = useState(null);
  const [stores, setStores] = useState([]);
  const [products, setProducts] = useState([]);
  const [status, setStatus] = useState("expiringSoon");
  const [writeOff, setWriteOff] = useState(null); // null | "confirm" | "busy"
  const [storeId, setStoreId] = useState("");
  const [category, setCategory] = useState("");
  const [search, setSearch] = useState("");
  const [modal, setModal] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState("");
  const [page, setPage] = useState(1);
  const [confirm, setConfirm] = useState(null); // { selection, names }
  const [notice, setNotice] = useState("");
  const debouncedSearch = useDebounced(search.trim(), 300);

  useEffect(() => {
    fetchAll(listStores, "stores").then(setStores).catch(() => {});
    fetchAll(listProducts, "products").then(setProducts).catch(() => {});
  }, []);

  const filters = useMemo(
    () => ({
      status,
      storeId: storeId || undefined,
      category: category || undefined,
      search: debouncedSearch || undefined,
    }),
    [status, storeId, category, debouncedSearch],
  );

  // Only the newest request may update the list (filters can change mid-flight).
  const requestId = useRef(0);
  const load = useCallback(() => {
    const id = ++requestId.current;
    const isLatest = () => id === requestId.current;
    setState((s) => ({ ...s, loading: true, error: null }));
    listInventoryBatches({ ...filters, ...sortFor(filters.status), page, limit: PAGE_SIZE })
      .then((res) =>
        isLatest() &&
        setState({
          loading: false,
          error: null,
          batches: res.batches || [],
          total: res.pagination?.total ?? 0,
          pages: Math.max(1, res.pagination?.pages ?? 1),
        }),
      )
      .catch((error) => isLatest() && setState({ loading: false, error: extractErrorMessage(error), batches: [], total: 0, pages: 1 }));
  }, [filters, page]);

  const loadSummary = useCallback(() => {
    getInventorySummary({ storeId: storeId || undefined })
      .then(setSummary)
      .catch(() => setSummary(null));
  }, [storeId]);

  useEffect(load, [load]);
  useEffect(loadSummary, [loadSummary]);

  const reload = () => {
    load();
    loadSummary();
  };

  const writeOffOld = async () => {
    setWriteOff("busy");
    try {
      const { batches } = await writeOffExpired({ storeId: storeId || undefined });
      setNotice(`${formatNumber(batches)} expired batches written off.`);
      reload();
    } catch (error) {
      setNotice(extractErrorMessage(error, "Could not write off the expired stock."));
    } finally {
      setWriteOff(null);
    }
  };

  const categories = useMemo(() => [...new Set(products.map((p) => p.category))].sort(), [products]);

  const pageIds = useMemo(() => state.batches.map((b) => b._id), [state.batches]);
  const loadAllIds = useCallback(async () => {
    const res = await listInventoryBatchIds(filters);
    if (res.truncated) setNotice(`Only the first ${formatNumber(res.ids.length)} batches can be selected at once.`);
    return res.ids;
  }, [filters]);
  const selection = useSelection(pageIds, null, { total: state.total, loadAllIds });
  const { clear: clearSelection } = selection;

  // A new search or filter starts from page 1 with nothing ticked, so hidden
  // batches are never deleted by accident.
  useEffect(() => {
    setPage(1);
    clearSelection();
  }, [filters, clearSelection]);

  const openDeleteConfirm = () => {
    const byId = new Map(state.batches.map((b) => [b._id, b]));
    setConfirm({
      selection: { batches: selection.selectedIds },
      names: selection.selectedIds.map((id) => byId.get(id)?.batchId).filter(Boolean),
    });
  };

  const handleDeleted = (deleted) => {
    setConfirm(null);
    clearSelection();
    setNotice(`Deleted ${formatNumber(deleted.batches)} inventory batch${deleted.batches === 1 ? "" : "es"}.`);
    reload();
  };

  const handleCreate = async (values) => {
    setSubmitting(true);
    setFormError("");
    try {
      await createInventoryBatch(values);
      setModal(null);
      reload();
    } catch (error) {
      setFormError(extractErrorMessage(error, "Could not save batch."));
    } finally {
      setSubmitting(false);
    }
  };

  const handleUpdate = async (values) => {
    setSubmitting(true);
    setFormError("");
    try {
      await updateInventoryBatch(modal.batch._id, values);
      setModal(null);
      reload();
    } catch (error) {
      setFormError(extractErrorMessage(error, "Could not update batch."));
    } finally {
      setSubmitting(false);
    }
  };

  const activeTab = STATUS_TABS.find((t) => t.value === status);
  const currentPage = Math.min(page, state.pages);

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="font-display text-2xl text-ink">Inventory batches</h1>
          <p className="mt-1 text-sm text-muted">{activeTab.hint}</p>
        </div>
        <Button onClick={() => { setFormError(""); setModal({ mode: "create" }); }}>Add batch</Button>
      </div>

      {summary && (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          <StatCard
            label="On the shelf"
            value={formatCurrency(summary.onShelfStock.sellingValue)}
            hint={`${formatNumber(summary.onShelfStock.products)} products, ${formatNumber(summary.counts.onShelf)} batches`}
          />
          <StatCard
            label="Expiring soon"
            value={formatNumber(summary.counts.expiringSoon)}
            hint={`batches of ${formatNumber(summary.expiringSoon.products)} products, ${formatCurrency(summary.expiringSoon.sellingValue)}`}
          />
          <StatCard
            label="Sold before expiry"
            value={summary.soldInTime ? `${(summary.soldInTime.share * 100).toFixed(1)}%` : "-"}
            hint="of stock due in the last 30 days"
            tone="success"
          />
        </div>
      )}

      <div className="flex flex-wrap gap-2" role="tablist" aria-label="Batch status">
        {STATUS_TABS.map((tab) => (
          <button
            key={tab.value}
            role="tab"
            aria-selected={status === tab.value}
            onClick={() => setStatus(tab.value)}
            className={`rounded-full border px-4 py-1.5 text-sm font-medium transition-colors ${
              status === tab.value
                ? "border-ink bg-ink text-canvas"
                : "border-hairline text-muted hover:border-ink hover:text-ink"
            }`}
          >
            {tab.label}
            {summary && <span className="ml-2 opacity-70">{formatNumber(summary.counts[tab.value])}</span>}
          </button>
        ))}
      </div>

      {status === "expired" && summary?.expiredBeforeWriteOff?.batches > 0 && (
        <div className="flex flex-col gap-3 rounded-lg border border-hairline bg-surface-soft px-4 py-3 text-sm sm:flex-row sm:items-center sm:justify-between">
          <p className="text-body">
            {formatNumber(summary.expiredBeforeWriteOff.batches)} batches expired more than{" "}
            {summary.expiredBeforeWriteOff.days} days ago and are probably gone. Write them off to clear the list; they
            still count as waste.
          </p>
          {writeOff === "confirm" ? (
            <div className="flex shrink-0 gap-2">
              <Button size="sm" onClick={writeOffOld}>
                Write off {formatNumber(summary.expiredBeforeWriteOff.batches)}
              </Button>
              <Button size="sm" variant="ghost" onClick={() => setWriteOff(null)}>
                Cancel
              </Button>
            </div>
          ) : (
            <Button size="sm" variant="secondary" className="shrink-0" loading={writeOff === "busy"} onClick={() => setWriteOff("confirm")}>
              Write off
            </Button>
          )}
        </div>
      )}

      <div className="flex flex-col gap-3 sm:flex-row">
        <Input placeholder="Search by product or batch ID" value={search} onChange={(e) => setSearch(e.target.value)} className="sm:max-w-xs" />
        <Select value={storeId} onChange={(e) => setStoreId(e.target.value)} className="sm:max-w-xs">
          <option value="">All stores</option>
          {stores.map((s) => (
            <option key={s._id} value={s._id}>
              {s.name}
            </option>
          ))}
        </Select>
        <Select value={category} onChange={(e) => setCategory(e.target.value)} className="sm:max-w-xs">
          <option value="">All categories</option>
          {categories.map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </Select>
      </div>

      {notice && (
        <p className="rounded-md bg-emerald-50 px-3 py-2 text-sm text-emerald-700" role="status">
          {notice}
        </p>
      )}

      <SelectionBar
        selection={selection}
        totalCount={state.total}
        pageCount={state.batches.length}
        noun="batch"
        pluralNoun="batches"
        onDelete={openDeleteConfirm}
      />

      <Card className="p-0">
        {state.loading ? (
          <Spinner label="Loading inventory..." />
        ) : state.error ? (
          <ErrorState message={state.error} onRetry={load} />
        ) : state.batches.length === 0 ? (
          <EmptyState
            title="No inventory batches found"
            description={
              status === "onShelf" && !search && !category
                ? "Nothing on the shelf right now. Upload an inventory CSV or add a batch manually."
                : "Try another status, store, category or search."
            }
          />
        ) : (
          <>
          <Table
            columns={[
              <Checkbox
                key="all"
                label="Select all batches on this page"
                checked={selection.allPageSelected}
                indeterminate={selection.somePageSelected}
                onChange={selection.togglePage}
              />,
              "Batch", "Product", "Store", "Qty left", "Received", "Expires", "",
            ]}
          >
            {state.batches.map((b) => (
              <tr key={b._id} className={selection.isSelected(b._id) ? "bg-surface-soft" : ""}>
                <td className="w-10 px-4 py-3">
                  <Checkbox
                    label={`Select batch ${b.batchId}`}
                    checked={selection.isSelected(b._id)}
                    onChange={() => selection.toggle(b._id)}
                  />
                </td>
                <td className="px-4 py-3 font-mono text-xs text-muted">{b.batchId}</td>
                <td className="px-4 py-3 font-medium text-ink">{b.productId?.name || "-"}</td>
                <td className="px-4 py-3 text-muted">{b.storeId?.name || "-"}</td>
                <td className="px-4 py-3">
                  {formatNumber(b.quantityRemaining)}
                  {b.productId?.unit && b.productId.unit !== "pcs" && <span className="ml-1 text-xs text-muted">{b.productId.unit}</span>}
                </td>
                <td className="px-4 py-3 text-muted">{formatDate(b.receivedDate)}</td>
                <td className="px-4 py-3">
                  <ExpiryCell date={b.expirationDate} empty={!(b.quantityRemaining > 0)} />
                </td>
                <td className="px-4 py-3 text-right">
                  <div className="flex justify-end gap-2">
                    <button
                      className="text-xs font-medium text-ink underline"
                      onClick={() => { setFormError(""); setModal({ mode: "edit", batch: b }); }}
                    >
                      Edit
                    </button>
                  </div>
                </td>
              </tr>
            ))}
          </Table>
          <div className="px-4 pb-4">
            <Pagination page={currentPage} pages={state.pages} onPageChange={setPage} />
          </div>
          </>
        )}
      </Card>

      {confirm && (
        <ConfirmDeleteModal
          selection={confirm.selection}
          primary="batches"
          names={confirm.names}
          onClose={() => setConfirm(null)}
          onDeleted={handleDeleted}
        />
      )}

      {modal?.mode === "create" && (
        <Modal title="Add inventory batch" onClose={() => setModal(null)}>
          <AddBatchForm products={products} stores={stores} onSubmit={handleCreate} onCancel={() => setModal(null)} submitting={submitting} serverError={formError} />
        </Modal>
      )}
      {modal?.mode === "edit" && (
        <Modal title="Edit batch" onClose={() => setModal(null)}>
          <EditBatchForm batch={modal.batch} onSubmit={handleUpdate} onCancel={() => setModal(null)} submitting={submitting} serverError={formError} />
        </Modal>
      )}
    </div>
  );
}
