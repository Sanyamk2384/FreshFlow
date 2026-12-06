import mongoose from "mongoose";
import { DiscountRiskReport } from "../models/DiscountRiskReport.model.js";
import { Batch } from "../models/Batch.model.js";
import { Product } from "../models/Product.model.js";
import { Store } from "../models/Store.model.js";
import { actionableBatchFilter, addDays, daysUntilExpiry, startOfToday } from "../utils/batchStatus.js";
import { bestAction, projectBatches, riskFromUnsold } from "../utils/wasteProjection.js";
import { roundQty } from "../utils/quantity.js";
import { demandLookup, latestForecast } from "./forecastLookup.js";

// Built on the sales forecast, not on shelf life alone: for every product in every
// store, the forecast daily demand is played forward through the batches on the
// shelf (in selling order) to find what will still be there at each expiry. A batch
// is at risk only if the forecast says it won't sell out in time. The suggested
// action is the cheapest that sells it out: selling it first (shelf rotation), else
// the smallest discount whose learned sales lift is enough.

const DEFAULT_LIFTS = [10, 15, 20, 25, 30, 40, 50].map((discount) => ({
  discount,
  multiplier: 1 + discount / 100,
}));

const liftsByCategory = (report) => {
  const table = new Map((report.discountLift || []).map((row) => [row.category, row.lifts]));
  // Categories the model had no discounts for: the middle of the known ones.
  const all = [...table.values()];
  const median = all.length
    ? all[0].map((level, i) => {
        const values = all.map((lifts) => lifts[i]?.multiplier ?? 1).sort((a, b) => a - b);
        return { discount: level.discount, multiplier: values[Math.floor(values.length / 2)] };
      })
    : DEFAULT_LIFTS;
  return (category) => table.get(category) || median;
};

const money = (value) => Math.round(value * 100) / 100;

export async function generateDiscountRiskReport(ownerId, storeId = null) {
  const owner = new mongoose.Types.ObjectId(String(ownerId));
  const storeObjectId = storeId ? new mongoose.Types.ObjectId(String(storeId)) : null;
  const report = await latestForecast(owner, storeObjectId);
  const today = startOfToday();
  const { series } = demandLookup(report, today);
  const liftsFor = liftsByCategory(report);

  const batchQuery = { owner, ...actionableBatchFilter(today) };
  if (storeObjectId) batchQuery.storeId = storeObjectId;
  const batches = await Batch.find(batchQuery)
    .select("batchId productId storeId quantityRemaining receivedDate expirationDate")
    .sort({ receivedDate: 1, expirationDate: 1, _id: 1 })
    .lean();
  const productIds = [...new Set(batches.map((b) => String(b.productId)))];
  const [products, stores] = await Promise.all([
    Product.find({ owner, _id: { $in: productIds } })
      .select("sku name category unit costPrice sellingPrice")
      .lean(),
    Store.find({ owner }).select("name").lean(),
  ]);
  const productMap = new Map(products.map((p) => [String(p._id), p]));
  const storeName = new Map(stores.map((s) => [String(s._id), s.name]));

  const groups = new Map();
  for (const batch of batches) {
    const key = `${batch.productId}:${batch.storeId}`;
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(batch);
  }

  const items = [];
  let withoutForecast = 0;
  let totalAtRisk = 0; // predicted: on the shelf now, forecast not to sell in time
  let expiredValue = 0; // already expired, still on the shelf
  let totalAvoidable = 0;

  for (const [key, group] of groups) {
    const product = productMap.get(String(group[0].productId));
    if (!product) continue;
    const base = {
      productId: product._id,
      sku: product.sku,
      name: product.name,
      unit: product.unit,
      storeId: String(group[0].storeId),
      storeName: storeName.get(String(group[0].storeId)),
    };
    const cost = product.costPrice || 0;

    // Past expiry: nothing to forecast, it has to come off the shelf.
    const expired = group.filter((b) => daysUntilExpiry(b.expirationDate, today) <= 0);
    for (const b of expired) {
      const value = money(b.quantityRemaining * cost);
      expiredValue += value;
      items.push({
        ...base,
        batchId: b.batchId,
        quantityRemaining: b.quantityRemaining,
        expirationDate: b.expirationDate,
        daysToExpire: daysUntilExpiry(b.expirationDate, today),
        daysNeededToSell: 999,
        riskLevel: "CRITICAL_EXPIRED",
        riskFactor: 1,
        suggestedDiscountPercentage: 0,
        predictedUnsoldQuantity: b.quantityRemaining,
        predictedSellOutDate: null,
        wasteValueAtRisk: value,
        unsoldAfterDiscount: b.quantityRemaining,
        wasteValueAvoided: 0,
        recommendedAction: "Remove from shelf - expired",
      });
    }

    const onShelf = group.filter((b) => daysUntilExpiry(b.expirationDate, today) > 0);
    if (!onShelf.length) continue;
    const forecast = series.get(key);
    if (!forecast) {
      withoutForecast += onShelf.length; // no sales history to forecast from
      continue;
    }

    const plan = onShelf.map((b) => ({
      receivedDay: daysUntilExpiry(b.receivedDate, today),
      expiryDay: daysUntilExpiry(b.expirationDate, today),
      remaining: b.quantityRemaining,
    }));
    const projected = projectBatches(plan, forecast.at);
    const lifts = liftsFor(product.category);

    onShelf.forEach((b, i) => {
      const { unsold, sellOutDay } = projected[i];
      const riskLevel = riskFromUnsold(unsold, b.quantityRemaining, product.unit);
      if (riskLevel === "LOW") return;

      const daysToExpire = plan[i].expiryDay;
      const action = bestAction(plan, i, forecast.at, lifts, product.unit);
      const unsoldAfter = action.unsoldAfter;
      const clears = riskFromUnsold(unsoldAfter, b.quantityRemaining, product.unit) === "LOW";
      const atRisk = money(unsold * cost);
      const avoided = money(Math.max(0, unsold - unsoldAfter) * cost);
      totalAtRisk += atRisk;
      totalAvoidable += avoided;
      const daysNeededToSell = sellOutDay === null ? 999 : sellOutDay + 1;
      const front = action.rotate ? "put it in front of older stock" : "";
      let recommendedAction;
      if (!action.discount) {
        recommendedAction = clears ? "Sell first: put it in front of older stock" : "Move or donate before expiry";
      } else {
        recommendedAction = `Discount ${action.discount}% now${front ? ` and ${front}` : ""}`;
        if (!clears) recommendedAction += ", donate the rest before expiry";
      }

      items.push({
        ...base,
        batchId: b.batchId,
        quantityRemaining: b.quantityRemaining,
        expirationDate: b.expirationDate,
        daysToExpire,
        daysNeededToSell,
        riskLevel,
        riskFactor: Number((daysNeededToSell / daysToExpire).toFixed(2)),
        suggestedDiscountPercentage: action.discount,
        predictedUnsoldQuantity: unsold,
        predictedSellOutDate: sellOutDay === null ? null : addDays(today, sellOutDay),
        wasteValueAtRisk: atRisk,
        unsoldAfterDiscount: roundQty(unsoldAfter),
        wasteValueAvoided: avoided,
        recommendedAction,
      });
    });
  }

  // Soonest first, then the most money at stake.
  items.sort((a, b) => a.daysToExpire - b.daysToExpire || b.wasteValueAtRisk - a.wasteValueAtRisk);

  return DiscountRiskReport.create({
    owner,
    storeId: storeObjectId?.toString() ?? null,
    generatedAt: new Date(),
    totalBatchesEvaluated: batches.length,
    batchesWithoutForecast: withoutForecast,
    highRiskItemsCount: items.length,
    highRiskBatches: items,
    predictionReportId: report._id,
    forecastStartDate: report.forecastStartDate,
    totalWasteValueAtRisk: money(totalAtRisk),
    totalWasteValueAvoidable: money(totalAvoidable),
    expiredStockValue: money(expiredValue),
  });
}
