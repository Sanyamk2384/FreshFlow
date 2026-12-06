import mongoose from "mongoose";
import { InventoryAnalysisReport } from "../models/inventoryAnalysisReport.js";
import { Batch } from "../models/Batch.model.js";
import { Product } from "../models/Product.model.js";
import { batchStatusFilter } from "../utils/batchStatus.js";
import { latestForecast } from "./forecastLookup.js";

// Stock is judged by how many days of forecast demand it covers, against the
// product's shelf life: milk that lasts 2 days needs ~1 day of stock, rice can
// hold weeks. More stock than can sell before it expires is overstock (future
// waste); less than half a normal reorder cycle is understock.
const MAX_COVER_DAYS = 45;

export const targetCoverDays = (shelfLife) =>
  Math.min(14, Math.max(1, Math.round((shelfLife || 30) * 0.4)));

export function classifyInventoryStatus(currentStock, dailyDemand, shelfLife, unit = "pcs") {
  const target = targetCoverDays(shelfLife);
  const usefulDays = Math.min(shelfLife || MAX_COVER_DAYS, MAX_COVER_DAYS);
  const round = (qty) => (unit === "kg" || unit === "g" ? Math.ceil(qty * 10) / 10 : Math.ceil(qty));
  const reorder = Math.max(0, round(target * dailyDemand - currentStock));
  const daysOfSupply = dailyDemand > 0 ? Number((currentStock / dailyDemand).toFixed(1)) : null;
  const base = {
    daysOfSupply,
    targetCoverDays: target,
    monthsOfSupplyRemaining: daysOfSupply === null ? 99 : Number((daysOfSupply / 30).toFixed(2)),
  };

  if (currentStock <= 0) {
    return {
      ...base,
      status: "OUT_OF_STOCK",
      suggestedAction: dailyDemand > 0
        ? `Reorder now: about ${reorder} needed for the next ${target} day${target === 1 ? "" : "s"}.`
        : "Out of stock, and no sales are forecast.",
      recommendedReorderQuantity: reorder,
    };
  }
  if (dailyDemand <= 0) {
    return {
      ...base,
      status: "OVERSTOCKED",
      suggestedAction: "No sales forecast. Stop ordering and clear what is left.",
      recommendedReorderQuantity: 0,
    };
  }
  if (daysOfSupply > usefulDays) {
    return {
      ...base,
      status: "OVERSTOCKED",
      suggestedAction: `Stock covers ${daysOfSupply} days but keeps about ${usefulDays}. Pause orders; discount the oldest stock.`,
      recommendedReorderQuantity: 0,
    };
  }
  if (daysOfSupply < target * 0.5) {
    return {
      ...base,
      status: "UNDERSTOCKED",
      suggestedAction: `Only ${daysOfSupply} days of stock. Reorder about ${reorder}.`,
      recommendedReorderQuantity: reorder,
    };
  }
  return {
    ...base,
    status: "ADEQUATE",
    suggestedAction: "Stock matches forecast demand.",
    recommendedReorderQuantity: 0,
  };
}

// Scoped to one account: only its forecasts, batches and products are used.
export async function generateInventoryAnalysisReport(ownerId, storeId = null) {
  const storeObjectId = storeId ? new mongoose.Types.ObjectId(storeId) : null;
  const report = await latestForecast(ownerId, storeObjectId);

  // Average forecast daily sales per product over the next 30 days, summed over
  // the stores in scope.
  const velocityMap = new Map();
  for (const s of report.seriesForecasts) {
    if (storeObjectId && String(s.storeId) !== String(storeObjectId)) continue;
    const days = (s.daily || []).slice(0, 30);
    const avg = days.length ? days.reduce((a, b) => a + b, 0) / days.length : 0;
    const id = String(s.productId);
    velocityMap.set(id, (velocityMap.get(id) || 0) + avg);
  }
  const matchStage = {
    owner: new mongoose.Types.ObjectId(String(ownerId)),
    // Only sellable stock: expired leftovers are waste, not supply.
    ...batchStatusFilter("onShelf"),
  };
  if (storeObjectId) matchStage.storeId = storeObjectId;
  const stockAggregations = await Batch.aggregate([
    { $match: matchStage },
    { $group: { _id: "$productId", totalStock: { $sum: "$quantityRemaining" } } },
  ]);
  const stockMap = new Map(
    stockAggregations.map((item) => [item._id.toString(), item.totalStock]),
  );
  const productIds = [
    ...new Set([...velocityMap.keys(), ...stockMap.keys()]),
  ];
  const products = await Product.find({ owner: ownerId, _id: { $in: productIds } }).select("sku name shelfLife unit");
  const productMap = new Map(products.map((product) => [product._id.toString(), product]));
  const productStatuses = [];
  const counts = {
    OUT_OF_STOCK: 0,
    UNDERSTOCKED: 0,
    ADEQUATE: 0,
    OVERSTOCKED: 0,
  };

  for (const productId of productIds) {
    const product = productMap.get(productId);
    if (!product) continue;
    const dailyAverageQuantity = Number((velocityMap.get(productId) || 0).toFixed(3));
    const currentStock = stockMap.get(productId) || 0;
    // No stock and no forecast sales: not carried right now (e.g. out of season).
    if (currentStock <= 0 && dailyAverageQuantity <= 0) continue;
    const predictedMonthlySales = Number((dailyAverageQuantity * 30).toFixed(2));
    const status = classifyInventoryStatus(currentStock, dailyAverageQuantity, product.shelfLife, product.unit);
    counts[status.status] += 1;
    productStatuses.push({
      productId: product._id,
      sku: product.sku,
      name: product.name,
      currentStock,
      dailyAverageQuantity,
      predictedMonthlySales,
      ...status,
    });
  }

  return InventoryAnalysisReport.create({
    owner: ownerId,
    storeId: storeObjectId?.toString() ?? null,
    generatedAt: new Date(),
    totalProductsAnalyzed: productStatuses.length,
    outOfStockCount: counts.OUT_OF_STOCK,
    understockedCount: counts.UNDERSTOCKED,
    adequateCount: counts.ADEQUATE,
    overstockedCount: counts.OVERSTOCKED,
    productStatuses,
  });
}
