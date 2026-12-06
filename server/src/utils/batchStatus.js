// Where a batch is in its life, decided by its stock and expiry date:
// - onShelf: has stock and can still be sold (a batch is sellable while
//   received <= day < expiry, the same rule sales imports use)
// - expired: still has stock but is past its expiry date - this stock is waste
// - soldOut: nothing left
// Dates are stored as UTC midnight, so "today" is the start of the current UTC day.

const DAY_MS = 24 * 60 * 60 * 1000;

export const BATCH_STATUSES = ["onShelf", "expired", "soldOut", "all"];

// Expired batches younger than this still show up in the risk report as
// "remove from shelf"; older ones are history (counted as waste only).
export const RECENTLY_EXPIRED_DAYS = 7;

export const startOfToday = (now = new Date()) =>
  new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate()));

export const addDays = (date, days) => new Date(date.getTime() + days * DAY_MS);

// Selling days left: 1 = today is the last day, 0 or less = expired.
export const daysUntilExpiry = (expirationDate, today = startOfToday()) =>
  Math.round((new Date(expirationDate).getTime() - today.getTime()) / DAY_MS);

export const batchStatusFilter = (status, today = startOfToday()) => {
  switch (status) {
    case "onShelf":
      return { quantityRemaining: { $gt: 0 }, expirationDate: { $gt: today } };
    case "expired":
      return { quantityRemaining: { $gt: 0 }, expirationDate: { $lte: today } };
    case "soldOut":
      return { quantityRemaining: { $lte: 0 } };
    default:
      return {};
  }
};

// Batches the risk report should look at: on the shelf, or expired within the
// last few days (they still need to be taken off the shelf).
export const actionableBatchFilter = (today = startOfToday()) => ({
  quantityRemaining: { $gt: 0 },
  expirationDate: { $gte: addDays(today, -RECENTLY_EXPIRED_DAYS) },
});
