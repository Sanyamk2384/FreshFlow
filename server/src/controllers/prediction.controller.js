import mongoose from "mongoose";
import { requestProductPrediction } from "../services/prediction.service.js";
import { latestForecast } from "../services/forecastLookup.js";

export const generatePrediction = async (req, res) => {
  const { storeId, productId, forecastDays } = req.body || {};
  const result = await requestProductPrediction({
    owner_id: req.user.id,
    store_id: storeId || undefined,
    product_id: productId || undefined,
    forecast_days: forecastDays || undefined,
  });
  return res.status(201).json({ success: true, message: result.message, data: result });
};

// Summary of the newest forecast covering this store (no daily numbers): when it
// starts, how it did on the backtest, and the discount lifts it learned.
export const getLatestPrediction = async (req, res) => {
  const { storeId } = req.query;
  if (storeId && !mongoose.isValidObjectId(storeId))
    return res.status(400).json({ success: false, message: "Invalid store ID" });
  try {
    const report = await latestForecast(req.user.id, storeId || null);
    const { seriesForecasts, productForecasts, ...summary } = report;
    return res.status(200).json({
      success: true,
      data: { ...summary, totalSeries: seriesForecasts.length },
    });
  } catch (error) {
    return res.status(error.status || 500).json({ success: false, message: error.message });
  }
};
