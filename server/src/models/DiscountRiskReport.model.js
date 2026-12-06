import mongoose from "mongoose";

const batchRiskItemSchema = new mongoose.Schema(
  {
    batchId: { type: String, required: true },
    productId: {
      type: mongoose.Schema.Types.ObjectId,
      ref: "Product",
      required: true,
    },
    sku: { type: String, required: true },
    name: { type: String, required: true },
    storeId: { type: String, required: true },
    quantityRemaining: { type: Number, required: true },
    daysToExpire: { type: Number, required: true },
    daysNeededToSell: { type: Number, required: true },
    riskLevel: {
      type: String,
      enum: ["LOW", "MODERATE", "HIGH", "CRITICAL", "CRITICAL_EXPIRED"],
      required: true,
    },
    riskFactor: { type: Number, required: true },
    suggestedDiscountPercentage: { type: Number, required: true },
    // From the sales forecast: what is still on the shelf at expiry if nothing changes.
    storeName: { type: String },
    unit: { type: String },
    expirationDate: { type: Date },
    predictedUnsoldQuantity: { type: Number },
    predictedSellOutDate: { type: Date, default: null },
    wasteValueAtRisk: { type: Number },
    // With the suggested discount (sales lift learned from history).
    unsoldAfterDiscount: { type: Number },
    wasteValueAvoided: { type: Number },
    recommendedAction: { type: String },
  },
  { _id: false },
);

const discountRiskReportSchema = new mongoose.Schema(
  {
    owner: { type: mongoose.Schema.Types.ObjectId, ref: "User", required: true, index: true },
    storeId: { type: String, default: null },
    generatedAt: { type: Date, default: Date.now },
    totalBatchesEvaluated: { type: Number, required: true },
    // On the shelf but never sold, so there is no forecast to judge them by.
    batchesWithoutForecast: { type: Number, default: 0 },
    highRiskItemsCount: { type: Number, required: true },
    highRiskBatches: [batchRiskItemSchema],
    predictionReportId: { type: mongoose.Schema.Types.ObjectId, ref: "PredictionReport" },
    forecastStartDate: { type: Date },
    totalWasteValueAtRisk: { type: Number, default: 0 },
    totalWasteValueAvoidable: { type: Number, default: 0 },
    // Already expired and still on the shelf (cost price) - not a prediction.
    expiredStockValue: { type: Number, default: 0 },
  },
  { timestamps: true },
);

export const DiscountRiskReport = mongoose.model(
  "DiscountRiskReport",
  discountRiskReportSchema,
  "discount_risk_reports",
);
