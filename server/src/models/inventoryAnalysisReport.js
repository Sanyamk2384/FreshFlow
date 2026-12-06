import mongoose from "mongoose";

const productInventoryStatusSchema = new mongoose.Schema(
  {
    productId: {
      type: mongoose.Schema.Types.ObjectId,
      ref: "Product",
      required: true,
    },
    sku: { type: String, required: true },
    name: { type: String, required: true },
    currentStock: { type: Number, required: true },
    dailyAverageQuantity: { type: Number, required: true },
    predictedMonthlySales: { type: Number, required: true },
    monthsOfSupplyRemaining: { type: Number, required: true }, // daysOfSupply / 30
    daysOfSupply: { type: Number, default: null }, // stock / forecast daily sales
    targetCoverDays: { type: Number }, // days of stock worth holding for its shelf life
    status: {
      type: String,
      enum: ["OUT_OF_STOCK", "UNDERSTOCKED", "ADEQUATE", "OVERSTOCKED"],
      required: true,
    },
    suggestedAction: { type: String, required: true },
    recommendedReorderQuantity: { type: Number, default: 0 },
  },
  { _id: false },
);

const inventoryAnalysisReportSchema = new mongoose.Schema(
  {
    owner: { type: mongoose.Schema.Types.ObjectId, ref: "User", required: true, index: true },
    storeId: { type: String, default: null },
    generatedAt: { type: Date, default: Date.now },
    totalProductsAnalyzed: { type: Number, required: true },
    outOfStockCount: { type: Number, default: 0 },
    understockedCount: { type: Number, default: 0 },
    adequateCount: { type: Number, default: 0 },
    overstockedCount: { type: Number, default: 0 },
    productStatuses: [productInventoryStatusSchema],
  },
  { timestamps: true },
);

export const InventoryAnalysisReport = mongoose.model(
  "InventoryAnalysisReport",
  inventoryAnalysisReportSchema,
  "inventory_analysis_reports",
);
