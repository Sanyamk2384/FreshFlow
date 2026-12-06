import mongoose from "mongoose";
import PredictionReport from "../models/PredictionReport.model.js";
import { daysUntilExpiry, startOfToday } from "../utils/batchStatus.js";

const notFound = (message) => Object.assign(new Error(message), { status: 404 });

// The newest forecast that covers this store: one made for the store itself, or
// one made for all stores (it holds every store's daily forecast).
export const latestForecast = async (ownerId, storeId = null) => {
  const query = { owner: ownerId, "seriesForecasts.0": { $exists: true } };
  if (storeId) query.storeId = { $in: [new mongoose.Types.ObjectId(String(storeId)), null] };
  else query.storeId = null;
  const report = await PredictionReport.findOne(query).sort({ createdAt: -1 }).lean();
  if (!report) {
    throw notFound("No sales forecast yet. Run the forecast first.");
  }
  return report;
};

// Per product-store daily demand from today on. Forecasts start the day after the
// last uploaded sale; days before today are skipped. Past the forecast horizon the
// average of its last week is used.
export const demandLookup = (report, today = startOfToday()) => {
  const offset = report.forecastStartDate
    ? -daysUntilExpiry(report.forecastStartDate, today)
    : 0;
  const series = new Map();
  for (const s of report.seriesForecasts || []) {
    const daily = s.daily || [];
    const tail = daily.slice(-7);
    const after = tail.length ? tail.reduce((a, b) => a + b, 0) / tail.length : 0;
    series.set(`${s.productId}:${s.storeId}`, {
      at: (day) => {
        const i = day + Math.max(0, offset);
        return i < daily.length ? daily[i] : after;
      },
      historyDays: s.historyDays ?? 0,
    });
  }
  return { series, staleDays: Math.max(0, offset) };
};
