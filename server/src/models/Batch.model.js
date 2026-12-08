import mongoose from "mongoose";
import { isValidQuantity } from "../utils/quantity.js";

const batchSchema = new mongoose.Schema(
  {
    owner: { type: mongoose.Schema.Types.ObjectId, ref: "User", required: true, index: true },
    productId: {
      type: mongoose.Schema.Types.ObjectId,
      ref: "Product",
      required: true,
      index: true,
    },
    batchId: { type: String, required: true, trim: true },
    uploadId: { type: mongoose.Schema.Types.ObjectId, ref: "Upload", index: true },
    storeId: {
      type: mongoose.Schema.Types.ObjectId,
      ref: "Store",
      required: true,
    },
    quantityRemaining: {
      type: Number,
      required: true,
      min: 0,
      validate: isValidQuantity,
    },
    initialQuantity: {
      type: Number,
      required: true,
      min: 0,
      validate: isValidQuantity,
    },
    expirationDate: { type: Date, required: true, index: true },
    receivedDate: { type: Date, required: true, index: true },
    // Expired stock the owner took off the shelf: moved here from quantityRemaining,
    // so it stays counted as waste but no longer shows as on the shelf.
    writtenOffQuantity: { type: Number, default: 0, min: 0, validate: isValidQuantity },
    writtenOffAt: { type: Date, default: null },
  },
  { timestamps: true },
);

batchSchema.index({
  productId: 1,
  storeId: 1,
  expirationDate: 1,
  quantityRemaining: 1,
});

// Sales imports look up "batches of these products that were on the shelf between
// two dates": with received date and stock in the index, MongoDB can filter
// without opening every future or used-up batch.
batchSchema.index({
  productId: 1,
  storeId: 1,
  expirationDate: 1,
  receivedDate: 1,
  quantityRemaining: 1,
});

// Inventory list and summary: one account's batches by status (stock + expiry),
// optionally for one store.
batchSchema.index({ owner: 1, storeId: 1, expirationDate: 1, quantityRemaining: 1 });
batchSchema.index({ owner: 1, expirationDate: 1, quantityRemaining: 1 });

export const Batch = mongoose.model("Batch", batchSchema);
