import mongoose from "mongoose";
import { Batch } from "../models/Batch.model.js";
import { Product } from "../models/Product.model.js";
import { Store } from "../models/Store.model.js";
import { validateInventoryRow } from "../validations/inventoryValidator.js";
import { parseQuantity } from "../utils/quantity.js";
import {
  ORDER_ONLY_SHELF_LIFE,
  WARNING_DAYS,
  WRITE_OFF_AFTER_DAYS,
  addDays,
  batchStatusFilter,
  startOfToday,
} from "../utils/batchStatus.js";

const invalidRequest = (message) =>
  Object.assign(new Error(message), { status: 400 });
const notFound = (message) =>
  Object.assign(new Error(message), { status: 404 });


// Every function is scoped to one account (`ownerId`): SKUs and store codes are
// looked up only among that account's products and stores.

export const saveInventoryBatch = async (records, { ownerId, uploadId } = {}) => {
  if (!records.length) return;

  const skus = [...new Set(records.map(({ sku }) => sku))];
  const storeCodes = [...new Set(records.map(({ storeCode }) => storeCode))];
  const [products, stores] = await Promise.all([
    Product.find({ owner: ownerId, sku: { $in: skus } })
      .select("_id sku")
      .lean(),
    Store.find({ owner: ownerId, storeCode: { $in: storeCodes } })
      .select("_id storeCode")
      .lean(),
  ]);
  const productsBySku = new Map(
    products.map((product) => [product.sku, product._id]),
  );
  const storesByCode = new Map(
    stores.map((store) => [store.storeCode, store._id]),
  );

  const batches = records.map((record) => {
    const productId = productsBySku.get(record.sku);
    const storeId = storesByCode.get(record.storeCode);
    if (!productId || !storeId) {
      throw invalidRequest(
        `Unknown product SKU or store code for batch ${record.batchId}`,
      );
    }

    return {
      batchId: record.batchId,
      owner: ownerId,
      ...(uploadId && { uploadId }),
      productId,
      storeId,
      quantityRemaining: record.quantityRemaining,
      initialQuantity: record.initialQuantity,
      expirationDate: record.expirationDate,
      receivedDate: record.receivedDate,
    };
  });

  return Batch.insertMany(batches, { ordered: true });
};

export const addBatches = async (input, ownerId) => {
  input ??= {};
  const validation = validateInventoryRow({
    batch_id: input.batchId ?? input.batch_id,
    sku: input.sku,
    store_code: input.storeCode ?? input.store_code,
    quantity_current: input.quantityRemaining ?? input.quantity_current,
    quantity_received: input.initialQuantity ?? input.quantity_received,
    expiry_date: input.expirationDate ?? input.expiry_date,
    received_date: input.receivedDate ?? input.received_date,
  });

  if (!validation.isValid) throw invalidRequest(validation.errors.join(", "));
  const [product, store] = await Promise.all([
    Product.findOne({ owner: ownerId, sku: validation.data.sku }).select("_id"),
    Store.findOne({ owner: ownerId, storeCode: validation.data.storeCode }).select("_id"),
  ]);
  if (!product || !store)
    throw invalidRequest("Unknown product SKU or store code");

  return Batch.create({
    ...validation.data,
    owner: ownerId,
    productId: product._id,
    storeId: store._id,
  });
};

export const deleteBatch = async (batchId, ownerId) => {
  if (!mongoose.isValidObjectId(batchId))
    throw invalidRequest("Invalid batch ID");
  const deletedBatch = await Batch.findOneAndDelete({ _id: batchId, owner: ownerId });
  if (!deletedBatch) throw notFound("Batch not found");
  return { message: "Batch successfully deleted", deletedBatch };
};

export const updateBatch = async (batchId, input, ownerId) => {
  input ??= {};
  if (!mongoose.isValidObjectId(batchId))
    throw invalidRequest("Invalid batch ID");
  const existingBatch = await Batch.findOne({ _id: batchId, owner: ownerId });
  if (!existingBatch) throw notFound("Batch not found");

  const allowedFields = [
    "batchId",
    "quantityRemaining",
    "initialQuantity",
    "expirationDate",
    "receivedDate",
  ];
  const updates = {};
  for (const field of allowedFields) {
    if (input[field] !== undefined) updates[field] = input[field];
  }
  if (input.sku !== undefined) {
    const product = await Product.findOne({ owner: ownerId, sku: input.sku }).select("_id");
    if (!product) throw invalidRequest("Unknown product SKU");
    updates.productId = product._id;
  }
  if (input.storeCode !== undefined) {
    const store = await Store.findOne({ owner: ownerId, storeCode: input.storeCode }).select(
      "_id",
    );
    if (!store) throw invalidRequest("Unknown store code");
    updates.storeId = store._id;
  }
  if (input.quantity_current !== undefined)
    updates.quantityRemaining = input.quantity_current;
  if (input.quantity_received !== undefined)
    updates.initialQuantity = input.quantity_received;
  if (input.expiry_date !== undefined)
    updates.expirationDate = input.expiry_date;
  if (input.received_date !== undefined)
    updates.receivedDate = input.received_date;

  if (Object.keys(updates).length === 0)
    throw invalidRequest("No valid fields to update");
  const nextRemaining = parseQuantity(
    updates.quantityRemaining ?? existingBatch.quantityRemaining,
  );
  const nextInitial = parseQuantity(
    updates.initialQuantity ?? existingBatch.initialQuantity,
  );
  if (Number.isNaN(nextRemaining))
    throw invalidRequest("Invalid quantityRemaining");
  if (Number.isNaN(nextInitial) || nextInitial < nextRemaining)
    throw invalidRequest(
      "initialQuantity must be a number (max 3 decimals) at least as large as quantityRemaining",
    );
  updates.quantityRemaining = nextRemaining;
  updates.initialQuantity = nextInitial;

  const updatedBatch = await Batch.findOneAndUpdate(
    { _id: batchId, owner: ownerId },
    { $set: updates },
    { new: true, runValidators: true },
  );
  if (!updatedBatch) throw notFound("Batch not found");
  return updatedBatch;
};

// On the shelf and inside its product's warning window (1 day for milk, a month
// for shampoo: see WARNING_DAYS).
export const expiringSoonFilter = async (ownerId, today = startOfToday()) => {
  const products = await Product.find({ owner: ownerId }).select("shelfLife").lean();
  const groups = WARNING_DAYS.map((g) => ({ days: g.days, ids: [] }));
  for (const p of products) {
    const i = WARNING_DAYS.findIndex((g) => (p.shelfLife || 1) <= g.maxShelfLife);
    groups[i].ids.push(p._id);
  }
  return {
    quantityRemaining: { $gt: 0 },
    $or: groups
      .filter((g) => g.ids.length && g.days > 0)
      .map((g) => ({ productId: { $in: g.ids }, expirationDate: { $gt: today, $lte: addDays(today, g.days) } })),
  };
};

const statusFilter = (ownerId, status) =>
  status === "expiringSoon" ? expiringSoonFilter(ownerId) : batchStatusFilter(status);

const escapeRegex = (text) => text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

// Builds the batch query for the list filters. storeId/productId must already
// be valid ObjectIds; search matches the batch ID or the product name.
export const buildBatchQuery = async (
  ownerId,
  { storeId, productId, status = "all", search, category } = {},
) => {
  const { $or: soon, ...filter } = await statusFilter(ownerId, status);
  const query = { owner: ownerId, ...filter };
  if (storeId) query.storeId = storeId;

  const and = soon ? [{ $or: soon }] : [];
  if (productId) and.push({ productId });
  if (category) {
    const ids = await Product.find({ owner: ownerId, category }).distinct("_id");
    and.push({ productId: { $in: ids } });
  }
  const text = search?.trim();
  if (text) {
    const pattern = new RegExp(escapeRegex(text), "i");
    const ids = await Product.find({ owner: ownerId, name: pattern }).distinct("_id");
    and.push({ $or: [{ batchId: pattern }, { productId: { $in: ids } }] });
  }
  if (and.length) query.$and = and;
  return query;
};

export const getBatches = async (ownerId, filters = {}, options = {}) => {
  const query = await buildBatchQuery(ownerId, filters);
  const page = Math.max(1, Number.parseInt(options.page, 10) || 1);
  const limit = Math.min(
    500,
    Math.max(1, Number.parseInt(options.limit, 10) || 10),
  );
  const skip = (page - 1) * limit;
  const sort = { ...(options.sort || { expirationDate: 1 }), _id: 1 };
  const [batches, total] = await Promise.all([
    Batch.find(query)
      .populate("productId", "sku name category unit")
      .populate("storeId", "storeCode name")
      .sort(sort)
      .skip(skip)
      .limit(limit)
      .lean(),
    Batch.countDocuments(query),
  ]);

  return {
    batches,
    pagination: { total, page, pages: Math.ceil(total / limit), limit },
  };
};

// Every batch ID matching the filters, for "select all pages". Capped at the
// bulk-delete limit so the result can be deleted in one go.
export const MAX_BATCH_IDS = 20000;
export const getBatchIds = async (ownerId, filters = {}) => {
  const query = await buildBatchQuery(ownerId, filters);
  const docs = await Batch.find(query).select("_id").limit(MAX_BATCH_IDS + 1).lean();
  const truncated = docs.length > MAX_BATCH_IDS;
  return {
    ids: docs.slice(0, MAX_BATCH_IDS).map((d) => String(d._id)),
    truncated,
  };
};

// Batch counts per status, plus how much stock expired unsold (waste) and what
// it cost the store.
export const getInventorySummary = async (ownerId, { storeId } = {}) => {
  const owner = new mongoose.Types.ObjectId(String(ownerId));
  const base = { owner, ...(storeId && { storeId: new mongoose.Types.ObjectId(String(storeId)) }) };
  const count = async (status) => Batch.countDocuments({ ...base, ...(await statusFilter(owner, status)) });

  // Batches whose expiry date fell in the last 30 days: how much of them sold in time.
  const today = startOfToday();
  const monthAgo = new Date(today.getTime() - 30 * 24 * 60 * 60 * 1000);
  await writeOffOrderOnly(owner, today);
  const soonFilter = await expiringSoonFilter(owner, today);
  const [onShelf, expired, soldOut, writtenOff, all, wasteByProduct, stockByProduct, recentlyDue, soonByProduct, oldExpired] = await Promise.all([
    count("onShelf"),
    count("expired"),
    count("soldOut"),
    count("writtenOff"),
    count("all"),
    Batch.aggregate([
      { $match: { ...base, ...batchStatusFilter("expired") } },
      { $group: { _id: "$productId", qty: { $sum: "$quantityRemaining" } } },
    ]),
    Batch.aggregate([
      { $match: { ...base, ...batchStatusFilter("onShelf") } },
      { $group: { _id: "$productId", qty: { $sum: "$quantityRemaining" } } },
    ]),
    Batch.aggregate([
      { $match: { ...base, expirationDate: { $gt: monthAgo, $lte: today } } },
      {
        $group: {
          _id: null,
          received: { $sum: "$initialQuantity" },
          left: { $sum: { $add: ["$quantityRemaining", { $ifNull: ["$writtenOffQuantity", 0] }] } },
          batches: { $sum: 1 },
        },
      },
    ]),
    Batch.aggregate([
      { $match: { ...base, ...soonFilter } },
      { $group: { _id: "$productId", qty: { $sum: "$quantityRemaining" }, batches: { $sum: 1 } } },
    ]),
    Batch.countDocuments({ ...base, ...writeOffFilter(today) }),
  ]);
  const due = recentlyDue[0];

  const productIds = [...wasteByProduct, ...stockByProduct, ...soonByProduct].map((row) => row._id);
  const products = await Product.find({ owner, _id: { $in: productIds } })
    .select("costPrice sellingPrice")
    .lean();
  const priceOf = new Map(products.map((p) => [String(p._id), p]));
  const value = (rows, field) =>
    Math.round(rows.reduce((sum, row) => sum + row.qty * (priceOf.get(String(row._id))?.[field] || 0), 0));

  return {
    counts: {
      expiringSoon: soonByProduct.reduce((n, row) => n + row.batches, 0),
      onShelf,
      expired,
      soldOut,
      writtenOff,
      all,
    },
    expiringSoon: { products: soonByProduct.length, sellingValue: value(soonByProduct, "sellingPrice") },
    // expired stock old enough for the bulk write-off
    expiredBeforeWriteOff: { batches: oldExpired, days: WRITE_OFF_AFTER_DAYS },
    expiredStock: {
      products: wasteByProduct.length,
      costValue: value(wasteByProduct, "costPrice"),
      sellingValue: value(wasteByProduct, "sellingPrice"),
    },
    // share of stock sold before its expiry date (batches due in the last 30 days)
    soldInTime: due?.received
      ? { share: Math.max(0, 1 - due.left / due.received), batches: due.batches, days: 30 }
      : null,
    onShelfStock: {
      products: stockByProduct.length,
      costValue: value(stockByProduct, "costPrice"),
      sellingValue: value(stockByProduct, "sellingPrice"),
    },
  };
};

// ------------------------------------------------------------- write-offs
// Taking expired stock off the shelf moves it from quantityRemaining to
// writtenOffQuantity: it stays counted as waste, and no longer shows as stock.

const writeOffFilter = (today = startOfToday()) => ({
  quantityRemaining: { $gt: 0 },
  expirationDate: { $lte: addDays(today, -WRITE_OFF_AFTER_DAYS) },
});

const writeOffUpdate = (now) => [
  {
    $set: {
      writtenOffQuantity: { $round: [{ $add: [{ $ifNull: ["$writtenOffQuantity", 0] }, "$quantityRemaining"] }, 3] },
      quantityRemaining: 0,
      writtenOffAt: now,
    },
  },
];

const asId = (id) => new mongoose.Types.ObjectId(String(id));

// Every batch that expired on or before `cutoff` and still has stock.
export const writeOffExpiredBefore = async (ownerId, cutoff, { storeId, productIds } = {}) => {
  const filter = {
    owner: asId(ownerId),
    quantityRemaining: { $gt: 0 },
    expirationDate: { $lte: cutoff },
    ...(storeId && { storeId: asId(storeId) }),
    ...(productIds && { productId: { $in: productIds } }),
  };
  const result = await Batch.updateMany(filter, writeOffUpdate(new Date()), { updatePipeline: true });
  return { batches: result.modifiedCount };
};

// Every batch that expired more than WRITE_OFF_AFTER_DAYS ago and still has stock.
export const writeOffOldExpired = (ownerId, { storeId } = {}) =>
  writeOffExpiredBefore(ownerId, addDays(startOfToday(), -WRITE_OFF_AFTER_DAYS), { storeId });

// Fresh food that lasts a week or less is thrown out at the end of its life without
// a to-do: write its expired leftovers off (they still count as waste).
export const writeOffOrderOnly = async (ownerId, today = startOfToday()) => {
  const productIds = await Product.find({ owner: asId(ownerId), shelfLife: { $lte: ORDER_ONLY_SHELF_LIFE } }).distinct("_id");
  if (!productIds.length) return { batches: 0 };
  return writeOffExpiredBefore(ownerId, today, { productIds });
};

// The expired batches of one "remove" suggestion. Returns what was written off,
// so it can be put back if the owner un-marks it.
export const writeOffBatches = async (ownerId, { storeId, productId, batchIds }) => {
  const filter = {
    owner: ownerId,
    storeId,
    productId,
    batchId: { $in: batchIds },
    quantityRemaining: { $gt: 0 },
    expirationDate: { $lte: startOfToday() },
  };
  const batches = await Batch.find(filter).select("_id quantityRemaining").lean();
  if (!batches.length) return [];
  await Batch.updateMany({ _id: { $in: batches.map((b) => b._id) } }, writeOffUpdate(new Date()), {
    updatePipeline: true,
  });
  return batches.map((b) => ({ batch: b._id, quantity: b.quantityRemaining }));
};

export const restoreWrittenOff = async (ownerId, entries = []) => {
  for (const { batch, quantity } of entries) {
    await Batch.updateOne({ _id: batch, owner: ownerId, writtenOffQuantity: { $gte: quantity } }, [
      {
        $set: {
          quantityRemaining: { $round: [{ $add: ["$quantityRemaining", quantity] }, 3] },
          writtenOffQuantity: { $round: [{ $subtract: ["$writtenOffQuantity", quantity] }, 3] },
        },
      },
      { $set: { writtenOffAt: { $cond: [{ $gt: ["$writtenOffQuantity", 0] }, "$writtenOffAt", null] } } },
    ], { updatePipeline: true });
  }
};
