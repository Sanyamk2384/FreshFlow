import mongoose from "mongoose";

const productForecastSchema = new mongoose.Schema({
  productId: {
    type: mongoose.Schema.Types.ObjectId,
    ref: "Product",
    required: true,
  },
  predictedTotalQuantity: {
    type: Number,
    required: true,
    min: 0,
  },
  predictedTotalRevenue: {
    type: Number,
    required: true,
    min: 0,
  },
  dailyAverageQuantity: {
    type: Number,
    required: true,
    min: 0,
  },
  confidenceNote: {
    type: String,
    default: "ML Predicted",
  },
});

// Daily forecast for one product in one store, starting at forecastStartDate.
const seriesForecastSchema = new mongoose.Schema(
  {
    productId: { type: mongoose.Schema.Types.ObjectId, ref: "Product", required: true },
    storeId: { type: mongoose.Schema.Types.ObjectId, ref: "Store", required: true },
    daily: { type: [Number], default: [] },
    totalQuantity: { type: Number, min: 0 },
    historyDays: { type: Number },
  },
  { _id: false },
);

const errorScoreSchema = new mongoose.Schema(
  { dailyWape: Number, weeklyWape: Number, bias: Number },
  { _id: false },
);

const predictionReportSchema = new mongoose.Schema(
  {
    owner: { type: mongoose.Schema.Types.ObjectId, ref: "User", required: true, index: true },
    storeId: {
      type: mongoose.Schema.Types.ObjectId,
      ref: "Store",
      default: null,
    },
    productIdFilter: {
      type: mongoose.Schema.Types.ObjectId,
      ref: "Product",
      default: null,
    },
    modelUsed: {
      type: String,
      required: true,
      enum: ["random_forest", "gradient_boosting", "global_gbm"],
    },
    forecastDays: {
      type: Number,
      required: true,
      min: 1,
      max: 365,
    },
    totalProductsAnalyzed: {
      type: Number,
      required: true,
    },
    productForecasts: [productForecastSchema],
    forecastStartDate: { type: Date },
    trainingDays: { type: Number },
    seriesForecasts: [seriesForecastSchema],
    // Backtest: the last 28 days hidden, forecast, and compared with simple rules.
    metrics: {
      holdoutDays: Number,
      holdoutStart: String,
      model: errorScoreSchema,
      baselines: {
        last28DayAverage: errorScoreSchema,
        sameWeekdayLast4Weeks: errorScoreSchema,
      },
    },
    // Sales multiplier at each discount %, learned from past discounts, by category.
    discountLift: [
      {
        _id: false,
        category: String,
        lifts: [{ _id: false, discount: Number, multiplier: Number }],
      },
    ],
    runSeconds: { type: Number },
  },
  { timestamps: true },
);

export default mongoose.model("PredictionReport", predictionReportSchema);
