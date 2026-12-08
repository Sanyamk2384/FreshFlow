import { useState } from "react";
import { Link } from "react-router-dom";
import Button from "./Button.jsx";
import { formatCurrency, formatNumber } from "../utils/format.js";

// The daily report's lists (built by the AI service): count cards and plain tables.

// Lists that get a card at the top, in this order. "pause" (skip the next order)
// only appears as a table.
export const CARD_LISTS = [
  ["restock", "Restock", "to order"],
  ["discount", "Sell first", "batches"],
  ["donate", "Donate / move", "items"],
  ["remove", "Remove", "expired items"],
  ["promotions", "Promotions", "to try or stop"],
];

const lakh = (v) => (v >= 1e5 ? `₹${(v / 1e5).toFixed(1)}L` : formatCurrency(v));

export const countOf = (report, key) =>
  (report?.stores || []).reduce(
    (n, s) => n + (s.tables || []).filter((t) => t.key === key).reduce((m, t) => m + t.count, 0),
    0,
  );

// Every card has the same three lines (label, number, note), each kept to one
// line, so the numbers line up across the row.
function CountCard({ label, value, hint, to, active, onClick }) {
  const body = (
    <>
      <p className="truncate text-xs font-medium uppercase tracking-wide text-muted" title={label}>{label}</p>
      <p className="mt-2 font-display text-3xl leading-none text-ink">{value}</p>
      <p className="mt-2 truncate text-xs text-muted-soft" title={hint}>{hint || " "}</p>
    </>
  );
  const cls = `flex h-full flex-col justify-start rounded-lg border bg-canvas p-5 text-left transition-colors ${
    active ? "border-ink" : "border-hairline hover:border-ink/40"
  }`;
  if (to) return <Link to={to} className={cls}>{body}</Link>;
  if (onClick) return <button onClick={onClick} className={cls}>{body}</button>;
  return <div className={cls}>{body}</div>;
}

// stock: { products, sellingValue } from the inventory summary (optional).
export function ActionCards({ report, stock, active, onSelect, linkTo }) {
  return (
    <div className={`grid grid-cols-2 gap-4 md:grid-cols-3 ${stock ? "xl:grid-cols-6" : "xl:grid-cols-5"}`}>
      {stock && (
        <CountCard
          label="In stock"
          value={formatNumber(stock.products)}
          hint={`products, ${lakh(stock.sellingValue)}`}
          to="/inventory"
        />
      )}
      {CARD_LISTS.map(([key, label, hint]) => (
        <CountCard
          key={key}
          label={label}
          value={formatNumber(countOf(report, key))}
          hint={hint}
          active={active === key}
          to={linkTo ? linkTo(key) : undefined}
          onClick={onSelect ? () => onSelect(key) : undefined}
        />
      ))}
    </div>
  );
}

const COLUMNS = [
  ["product", "Product"],
  ["sku", "SKU"],
  ["batch", "Batch"],
  ["quantity", "Qty"],
  ["when", null],
  ["action", "Action"],
];

const whenText = (v) => {
  if (!v) return "";
  if (!/^\d{4}-\d{2}-\d{2}/.test(String(v))) return v;
  return new Date(`${String(v).slice(0, 10)}T00:00:00Z`).toLocaleDateString("en-IN", {
    day: "2-digit",
    month: "short",
    timeZone: "UTC",
  });
};

function MarkButtons({ item, onMark }) {
  const [busy, setBusy] = useState(false);
  const mark = async (status) => {
    setBusy(true);
    try {
      await onMark(item, item.userStatus === status ? null : status);
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="flex justify-end gap-1">
      <Button size="sm" variant={item.userStatus === "done" ? "primary" : "secondary"} disabled={busy} onClick={() => mark("done")}>
        Done
      </Button>
      <Button size="sm" variant={item.userStatus === "skipped" ? "primary" : "ghost"} disabled={busy} onClick={() => mark("skipped")}>
        Skip
      </Button>
    </div>
  );
}

// The same list from every store in the report, as one (items carry storeName).
export const mergedList = (report, key) => {
  const stores = report?.stores || [];
  const tables = stores.map((s) => ({ s, t: (s.tables || []).find((t) => t.key === key) })).filter(({ t }) => t);
  if (!tables.length) return null;
  const many = stores.length > 1;
  return {
    ...tables[0].t,
    count: tables.reduce((n, { t }) => n + t.count, 0),
    items: tables.flatMap(({ s, t }) => t.items.map((item) => (many ? { ...item, storeName: s.name } : item))),
  };
};

// One list as a table. A donation or move lists several products under one
// suggestion: Done / Skip covers them all. limit = most rows to show.
export function ListTable({ table, onMark, limit }) {
  const rows = table.items.flatMap((item) => item.rows.map((row, i) => ({ item, row, first: i === 0, span: item.rows.length })));
  const shown = limit ? rows.slice(0, limit) : rows;
  const withStore = rows.some(({ item }) => item.storeName);
  const cols = COLUMNS.filter(([key]) => rows.some(({ row }) => row[key]));
  return (
    <div className="overflow-x-auto rounded-lg border border-hairline">
      <table className="w-full min-w-[640px] border-collapse text-left text-sm">
        <thead>
          <tr className="border-b border-hairline bg-surface-soft">
            {withStore && <th className="px-3 py-2 font-medium text-muted">Store</th>}
            {cols.map(([key, label]) => (
              <th key={key} className="whitespace-nowrap px-3 py-2 font-medium text-muted">
                {label || table.when}
              </th>
            ))}
            {onMark && <th className="px-3 py-2" />}
          </tr>
        </thead>
        <tbody>
          {shown.map(({ item, row, first, span }, i) => (
            // a line between suggestions only: the rows of one donation or move stay together
            <tr
              key={`${item._id || item.key}-${i}`}
              className={`${first && i > 0 ? "border-t border-hairline" : ""} ${item.userStatus ? "text-muted-soft" : "text-ink"}`}
            >
              {withStore && <td className="whitespace-nowrap px-3 py-2 text-muted">{item.storeName}</td>}
              {cols.map(([key]) => (
                <td
                  key={key}
                  className={`px-3 py-2 ${key === "product" ? "font-medium" : "whitespace-nowrap"} ${
                    key === "batch" || key === "sku" ? "font-mono text-xs" : ""
                  }`}
                >
                  {key === "when" ? whenText(row.when) : row[key] || ""}
                </td>
              ))}
              {onMark && first && (
                <td rowSpan={Math.min(span, shown.length - i)} className="px-3 py-1.5 align-top">
                  {item._id && <MarkButtons item={item} onMark={onMark} />}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      {limit && rows.length > limit && (
        <p className="border-t border-hairline px-3 py-2 text-xs text-muted">and {rows.length - limit} more</p>
      )}
    </div>
  );
}
