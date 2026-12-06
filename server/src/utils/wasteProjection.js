// Plays the daily sales forecast forward through one product's batches in one store
// and says how much of each batch will still be on the shelf when it expires.
//
// Batches are sold in the same order sales imports use (received first, then expiry),
// and a batch can be sold while received <= day < expiry. Days are counted from today
// (day 0). Expired batches are not passed in.

import { roundQty } from "./quantity.js";

export const MAX_PROJECTION_DAYS = 365;

/**
 * batches: [{ receivedDay, expiryDay, remaining }] in selling order (expiryDay > 0)
 * demandAt(day): forecast demand for that day
 * boost: optional { index, multiplier } - that batch is discounted, so while it is
 *        on the shelf with stock, demand is multiplied (learned discount lift)
 * returns [{ unsold, sellOutDay }] per batch (sellOutDay = day it ran out, or null)
 */
export const projectBatches = (batches, demandAt, boost = null) => {
  const remaining = batches.map((b) => b.remaining);
  const sellOutDay = batches.map(() => null);
  const unsold = batches.map(() => 0);
  const lastDay = Math.min(
    MAX_PROJECTION_DAYS,
    Math.max(0, ...batches.map((b) => b.expiryDay)),
  );

  const live = (i, day) =>
    batches[i].receivedDay <= day && day < batches[i].expiryDay && remaining[i] > 0;

  for (let day = 0; day < lastDay; day += 1) {
    let demand = Math.max(0, demandAt(day));
    if (boost && live(boost.index, day)) demand *= boost.multiplier;
    for (let i = 0; i < batches.length && demand > 1e-9; i += 1) {
      if (!live(i, day)) continue;
      const take = Math.min(remaining[i], demand);
      remaining[i] -= take;
      demand -= take;
      if (remaining[i] <= 1e-9) {
        remaining[i] = 0;
        sellOutDay[i] = day;
      }
    }
  }
  batches.forEach((b, i) => {
    // Still there when it expires (or beyond the projection window).
    unsold[i] = roundQty(remaining[i]);
  });
  return batches.map((_, i) => ({ unsold: unsold[i], sellOutDay: sellOutDay[i] }));
};

// Leftover small enough to ignore: half a piece, 50 g, or 2% of the batch.
export const negligibleLeftover = (quantity, unit) =>
  Math.max(unit === "kg" || unit === "g" ? 0.05 : 0.5, 0.02 * quantity);

/**
 * Smallest discount that sells the batch out before expiry.
 * lifts: [{ discount, multiplier }] ascending.
 * returns { discount, unsoldAfter } - the largest discount if none is enough,
 * or null if there are no lifts to try.
 */
export const findDiscount = (batches, index, demandAt, lifts, unit) => {
  let best = null;
  for (const { discount, multiplier } of lifts) {
    const result = projectBatches(batches, demandAt, { index, multiplier })[index];
    best = { discount, unsoldAfter: result.unsold };
    if (result.unsold <= negligibleLeftover(batches[index].remaining, unit)) return best;
  }
  return best;
};

const moveToFront = (batches, index) => [batches[index], ...batches.filter((_, i) => i !== index)];
const totalUnsold = (results, skip) =>
  results.reduce((sum, r, i) => (i === skip ? sum : sum + r.unsold), 0);

/**
 * What to do about batch `index`, cheapest first:
 * 1. sell it first (put it in front of older stock) - if that clears it without
 *    leaving more of the other batches unsold;
 * 2. otherwise the smallest discount that clears it (a discounted batch also goes
 *    to the front).
 * returns { rotate, discount, unsoldAfter }; discount is 0 when rotating is enough,
 * and the largest one tried when nothing clears it.
 */
export const bestAction = (batches, index, demandAt, lifts, unit) => {
  const quantity = batches[index].remaining;
  const before = projectBatches(batches, demandAt);
  const front = moveToFront(batches, index);
  const rotated = projectBatches(front, demandAt);
  const othersWorse = totalUnsold(rotated, 0) - totalUnsold(before, index);
  if (
    index !== 0 &&
    rotated[0].unsold <= negligibleLeftover(quantity, unit) &&
    othersWorse <= negligibleLeftover(quantity, unit)
  ) {
    return { rotate: true, discount: 0, unsoldAfter: rotated[0].unsold };
  }
  const option = findDiscount(front, 0, demandAt, lifts, unit);
  if (!option) return { rotate: index !== 0, discount: 0, unsoldAfter: rotated[0].unsold };
  return { rotate: index !== 0, ...option };
};

// Risk from the share of the batch the forecast says will be left at expiry.
export const riskFromUnsold = (unsold, quantity, unit) => {
  if (unsold <= negligibleLeftover(quantity, unit)) return "LOW";
  const share = unsold / quantity;
  if (share >= 0.5) return "CRITICAL";
  if (share >= 0.2) return "HIGH";
  return "MODERATE";
};
