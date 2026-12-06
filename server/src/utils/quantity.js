// Quantities can be whole pieces (12 pcs) or weights for loose items (0.75 kg),
// so they are decimals with at most 3 places (gram precision for kg).
export const QTY_DECIMALS = 3;
const FACTOR = 10 ** QTY_DECIMALS;
const MAX_QTY = 1e9;

// Rounds away floating-point noise such as 0.1 + 0.2 = 0.30000000000000004.
export const roundQty = (value) => Math.round(value * FACTOR) / FACTOR;

// Anything smaller than half a gram/unit-thousandth counts as zero.
export const EPSILON = 0.5 / FACTOR;

export const isValidQuantity = (value) =>
  typeof value === "number" &&
  Number.isFinite(value) &&
  value >= 0 &&
  value <= MAX_QTY &&
  roundQty(value) === value;

export const parseQuantity = (value) => {
  if (value == null || String(value).trim() === "") return Number.NaN;
  const parsed = Number(String(value).trim());
  return isValidQuantity(parsed) ? parsed : Number.NaN;
};
