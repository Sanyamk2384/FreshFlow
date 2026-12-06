import mongoose from "mongoose";

const productSchema = new mongoose.Schema(
  {
    owner: { type: mongoose.Schema.Types.ObjectId, ref: "User", required: true, index: true },
    sku: { type: String, required: true, trim: true },
    uploadId: { type: mongoose.Schema.Types.ObjectId, ref: "Upload", index: true },
    name: { type: String, required: true, trim: true },
    category: { type: String, required: true, index: true, trim: true },
    costPrice: { type: Number, required: true, min: 0 },
    sellingPrice: { type: Number, required: true, min: 0 },
    unit: { type: String, enum: ["pcs", "kg", "g", "pack"], default: "pcs" },
    // Printed barcode number, used to find the product when scanning on a phone.
    // Optional; blank values are stored as "not set".
    barcode: {
      type: String,
      trim: true,
      set: (value) => (value == null || String(value).trim() === "" ? undefined : String(value).trim()),
      match: [/^\d{8,14}$/, "Barcode must be 8-14 digits"],
    },
    shelfLife: {
      type: Number,
      required: true,
      min: 1,
      validate: Number.isSafeInteger,
    },
  },
  { timestamps: true },
);

// SKUs are unique per account, not across the whole app.
productSchema.index({ owner: 1, sku: 1 }, { unique: true });
// One product per barcode in an account; products without a barcode are ignored.
productSchema.index(
  { owner: 1, barcode: 1 },
  { unique: true, partialFilterExpression: { barcode: { $type: "string" } } },
);

export const Product = mongoose.model("Product", productSchema);
