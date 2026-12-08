export default function StatCard({ label, value, hint, tone = "neutral" }) {
  const toneClass = {
    neutral: "text-ink",
    success: "text-emerald-700",
    warning: "text-amber-700",
    danger: "text-red-700",
  }[tone];

  return (
    <div className="flex h-full flex-col rounded-lg border border-hairline bg-canvas p-5">
      <p className="truncate text-xs font-medium uppercase tracking-wide text-muted" title={label}>{label}</p>
      <p className={`mt-2 font-display text-3xl leading-none ${toneClass}`}>{value}</p>
      <p className="mt-2 truncate text-xs text-muted-soft" title={hint}>{hint || " "}</p>
    </div>
  );
}
