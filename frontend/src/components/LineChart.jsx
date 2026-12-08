import { useMemo, useState } from "react";

// Dependency-free line chart: one value axis, a line per series, a crosshair that
// snaps to the nearest day with a tooltip, a legend for 2+ series and a table view.
// Colours: validated categorical slots (blue, orange, green), assigned by series
// order, never by rank.
export const SERIES_COLORS = ["#257de0", "#e8730c", "#2a9d6b"];

const W = 720;
const H = 220;
const PAD = { top: 12, right: 12, bottom: 28, left: 64 };

const niceMax = (v) => {
  if (v <= 0) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  return Math.ceil(v / p / 2) * 2 * p;
};

export default function LineChart({ labels, series, format = (v) => v, formatLabel = (l) => l, title }) {
  const [hover, setHover] = useState(null);
  const [asTable, setAsTable] = useState(false);
  const max = useMemo(() => niceMax(Math.max(0, ...series.flatMap((s) => s.values))), [series]);
  if (!labels?.length || !series?.length) return null;

  const iw = W - PAD.left - PAD.right;
  const ih = H - PAD.top - PAD.bottom;
  const x = (i) => PAD.left + (labels.length === 1 ? iw / 2 : (i / (labels.length - 1)) * iw);
  const y = (v) => PAD.top + ih - (v / max) * ih;
  const ticks = [0, max / 2, max];

  const onMove = (e) => {
    const box = e.currentTarget.getBoundingClientRect();
    const px = ((e.clientX - box.left) / box.width) * W;
    const i = Math.round(((px - PAD.left) / iw) * (labels.length - 1));
    setHover(Math.max(0, Math.min(labels.length - 1, i)));
  };

  return (
    <div>
      <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
        {series.length > 1 ? (
          <div className="flex flex-wrap gap-4 text-xs text-body">
            {series.map((s, i) => (
              <span key={s.name} className="flex items-center gap-1.5">
                <span className="inline-block h-0.5 w-4 rounded" style={{ backgroundColor: SERIES_COLORS[i] }} />
                {s.name}
              </span>
            ))}
          </div>
        ) : (
          <span />
        )}
        <button className="text-xs text-muted underline hover:text-ink" onClick={() => setAsTable((v) => !v)}>
          {asTable ? "Show chart" : "Show as table"}
        </button>
      </div>

      {asTable ? (
        <div className="max-h-64 overflow-auto">
          <table className="w-full text-left text-xs">
            <thead className="text-muted">
              <tr>
                <th className="py-1 pr-3 font-medium">Day</th>
                {series.map((s) => (
                  <th key={s.name} className="py-1 pr-3 font-medium">{s.name}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {labels.map((l, i) => (
                <tr key={l} className="border-t border-hairline">
                  <td className="py-1 pr-3 text-muted">{formatLabel(l)}</td>
                  {series.map((s) => (
                    <td key={s.name} className="py-1 pr-3 text-ink">{format(s.values[i])}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="relative">
          <svg
            viewBox={`0 0 ${W} ${H}`}
            className="w-full"
            role="img"
            aria-label={title}
            onMouseMove={onMove}
            onMouseLeave={() => setHover(null)}
          >
            {ticks.map((t) => (
              <g key={t}>
                <line x1={PAD.left} x2={W - PAD.right} y1={y(t)} y2={y(t)} stroke="#ececec" strokeWidth="1" />
                <text x={PAD.left - 8} y={y(t) + 4} textAnchor="end" fontSize="11" fill="#6b6b6b">
                  {format(t)}
                </text>
              </g>
            ))}
            {[0, Math.floor((labels.length - 1) / 2), labels.length - 1].map((i, k) => (
              <text key={i} x={x(i)} y={H - 8} textAnchor={["start", "middle", "end"][k]} fontSize="11" fill="#6b6b6b">
                {formatLabel(labels[i])}
              </text>
            ))}
            {series.map((s, si) => (
              <polyline
                key={s.name}
                fill="none"
                stroke={SERIES_COLORS[si]}
                strokeWidth="2"
                strokeLinejoin="round"
                strokeLinecap="round"
                points={s.values.map((v, i) => `${x(i)},${y(v)}`).join(" ")}
              />
            ))}
            {hover != null && (
              <g>
                <line x1={x(hover)} x2={x(hover)} y1={PAD.top} y2={PAD.top + ih} stroke="#9a9a9a" strokeWidth="1" />
                {series.map((s, si) => (
                  <circle key={s.name} cx={x(hover)} cy={y(s.values[hover])} r="4" fill={SERIES_COLORS[si]}
                          stroke="#ffffff" strokeWidth="2" />
                ))}
              </g>
            )}
            {/* full-height hit area: the pointer never has to land on a line */}
            <rect x={PAD.left} y={PAD.top} width={iw} height={ih} fill="transparent" />
          </svg>
          {hover != null && (
            <div
              className="pointer-events-none absolute top-2 whitespace-nowrap rounded-md border border-hairline bg-canvas px-3 py-2 text-xs shadow-sm"
              style={{ left: `${(x(hover) / W) * 100}%`, transform: hover > labels.length / 2 ? "translateX(-105%)" : "translateX(5%)" }}
            >
              <p className="mb-1 font-medium text-ink">{formatLabel(labels[hover])}</p>
              {series.map((s, si) => (
                <p key={s.name} className="flex items-center gap-1.5 text-body">
                  <span className="inline-block h-0.5 w-3 rounded" style={{ backgroundColor: SERIES_COLORS[si] }} />
                  {series.length > 1 && <span className="text-muted">{s.name}</span>}
                  <span className="text-ink">{format(s.values[hover])}</span>
                </p>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
