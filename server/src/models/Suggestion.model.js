import mongoose from "mongoose";

export const USER_STATUSES = ["done", "skipped"];

// One suggestion from a daily report (written by the AI service). The owner marks
// it Done or Skipped here; later reports read that when they check outcomes.
const suggestionSchema = new mongoose.Schema(
  {
    owner: { type: mongoose.Schema.Types.ObjectId, ref: "User", required: true, index: true },
    reportId: { type: mongoose.Schema.Types.ObjectId, ref: "DailyReport", index: true },
    storeId: { type: mongoose.Schema.Types.ObjectId, ref: "Store" },
    key: { type: String, index: true },
    type: { type: String },
    status: { type: String },
    userStatus: { type: String, enum: [...USER_STATUSES, null], default: null },
    // batches written off when a "remove" suggestion was marked done: [{ batch, quantity }]
    writtenOff: { type: Array, default: undefined },
    userNote: { type: String, trim: true, maxlength: 500 },
    userStatusAt: { type: Date },
  },
  { strict: false, collection: "suggestions" },
);

export const Suggestion = mongoose.model("Suggestion", suggestionSchema);
