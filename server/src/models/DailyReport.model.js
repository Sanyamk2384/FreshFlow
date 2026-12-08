import mongoose from "mongoose";

// Written by the AI service (AIModel/app/daily_report.py): one report per account
// per day, optionally for one store. The server only reads it, so the schema is
// open; the fields listed are the ones queried here.
const dailyReportSchema = new mongoose.Schema(
  {
    owner: { type: mongoose.Schema.Types.ObjectId, ref: "User", required: true, index: true },
    storeId: { type: mongoose.Schema.Types.ObjectId, ref: "Store", default: null },
    reportDate: { type: Date, required: true },
    dataThrough: { type: Date },
    generatedAt: { type: Date },
  },
  { strict: false, collection: "dailyreports" },
);

dailyReportSchema.index({ owner: 1, storeId: 1, reportDate: -1 });

export const DailyReport = mongoose.model("DailyReport", dailyReportSchema);
