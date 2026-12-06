import mongoose from "mongoose";
import { Sale } from "../models/Sale.model.js";
import { Batch } from "../models/Batch.model.js";
import { Product } from "../models/Product.model.js";
import { Store } from "../models/Store.model.js";
import { Upload } from "../models/Upload.model.js";
import { roundQty, EPSILON } from "../utils/quantity.js";

const invalidRequest = (message) => Object.assign(new Error(message), { status: 400 });
const pagination = (options = {}) => {
  const page = Math.max(1, Number.parseInt(options.page, 10) || 1);
  const limit = Math.min(100, Math.max(1, Number.parseInt(options.limit, 10) || 10));
  return { page, limit, skip: (page - 1) * limit };
};

// A batch can only supply a sale if it was on the shelf that day: received on or
// before the sale date and not yet expired (sellable up to the day before expiry).
// Without a saleDate every batch is eligible (kept for direct callers/tests).
const isOnShelf = (batch, saleDate) =>
  !saleDate ||
  ((!batch.receivedDate || batch.receivedDate <= saleDate) &&
    (!batch.expirationDate || batch.expirationDate > saleDate));

// Takes stock oldest-first (FIFO) from `availableBatches` (already sorted) and
// returns how much of the request could not be covered.
export const allocateFifoStock = (availableBatches, requestedQuantity, deductions, saleDate) => {
  let unfulfilled = roundQty(requestedQuantity);
  for (const batch of availableBatches) {
    if (unfulfilled < EPSILON) break;
    if (!isOnShelf(batch, saleDate)) continue;
    const quantity = roundQty(Math.min(batch.remaining, unfulfilled));
    if (quantity < EPSILON) continue;
    batch.remaining = roundQty(batch.remaining - quantity);
    unfulfilled = roundQty(unfulfilled - quantity);
    const key = batch.id.toString();
    deductions.set(key, {
      id: batch.id,
      quantity: roundQty((deductions.get(key)?.quantity || 0) + quantity),
    });
  }
  return unfulfilled < EPSILON ? 0 : unfulfilled;
};

// Writes each batch's new stock level, computed (and rounded) here so decimal
// deductions never leave float noise like 0.30000000000000004. The filter on the
// level we read makes the update fail - and the transaction abort - if anything
// else changed that batch in the meantime.
export const stockUpdateOps = (batches) =>
  batches
    .filter((batch) => batch.remaining !== batch.original)
    .map((batch) => ({
      updateOne: {
        filter: { _id: batch.id, quantityRemaining: batch.original },
        update: { $set: { quantityRemaining: Math.max(0, roundQty(batch.remaining)) } },
      },
    }));

// Scoped to one account (`ownerId`): SKUs, store codes and stock come only from
// that account's data.
export const saveSalesBatch = async (records, { ownerId, uploadId } = {}) => {
  if (!records.length) return;

  const skus = [...new Set(records.map(({ sku }) => sku))];
  const storeCodes = [...new Set(records.map(({ storeCode }) => storeCode))];
  const session = await mongoose.startSession();

  try {
    await session.withTransaction(async () => {
      // Sequential, not Promise.all: concurrent operations on the same transaction
      // session are rejected outside a sharded cluster ("active transaction number"
      // conflict) - a single session can only run one op at a time.
      const products = await Product.find({ owner: ownerId, sku: { $in: skus } }).select("_id sku").session(session);
      const stores = await Store.find({ owner: ownerId, storeCode: { $in: storeCodes } }).select("_id storeCode").session(session);
      const productsBySku = new Map(products.map((product) => [product.sku, product._id]));
      const storesByCode = new Map(stores.map((store) => [store.storeCode, store._id]));
      const saleDocuments = [];
      const deductions = new Map();
      const ordered = [...records].sort((a, b) => a.date - b.date);

      // One query for every batch these rows could draw from: same products and
      // stores, stock left, and on the shelf at some point in this chunk's dates.
      // Each sale then picks the batches that were on the shelf on its own date,
      // so a year of past sales can be imported against past deliveries.
      const firstDate = ordered[0].date;
      const lastDate = ordered[ordered.length - 1].date;
      const candidateBatches = await Batch.find({
        owner: ownerId,
        productId: { $in: [...productsBySku.values()] },
        storeId: { $in: [...storesByCode.values()] },
        quantityRemaining: { $gt: 0 },
        receivedDate: { $lte: lastDate },
        expirationDate: { $gt: firstDate },
      })
        .select("_id productId storeId quantityRemaining receivedDate expirationDate")
        .sort({ receivedDate: 1, expirationDate: 1, _id: 1 })
        .session(session)
        .lean();
      const batchesByInventoryKey = new Map();
      for (const batch of candidateBatches) {
        const key = `${batch.productId}:${batch.storeId}`;
        if (!batchesByInventoryKey.has(key)) batchesByInventoryKey.set(key, []);
        batchesByInventoryKey.get(key).push({
          id: batch._id,
          remaining: batch.quantityRemaining,
          original: batch.quantityRemaining,
          receivedDate: batch.receivedDate,
          expirationDate: batch.expirationDate,
        });
      }

      for (const record of ordered) {
        const productId = productsBySku.get(record.sku);
        const storeId = storesByCode.get(record.storeCode);
        if (!productId || !storeId) {
          throw invalidRequest(`Unknown product SKU or store code in sales row`);
        }

        const inventoryKey = `${productId}:${storeId}`;
        const availableBatches = batchesByInventoryKey.get(inventoryKey) || [];
        const unfulfilled = allocateFifoStock(
          availableBatches,
          record.quantitySold,
          deductions,
          record.date,
        );
        if (unfulfilled > 0) {
          const day = record.date.toISOString().slice(0, 10);
          throw invalidRequest(
            `Insufficient stock for SKU ${record.sku} at store ${record.storeCode} on ${day}: ` +
              `no unexpired batch received by that date covers ${unfulfilled} more`,
          );
        }

        saleDocuments.push({
          owner: ownerId,
          productId,
          storeId,
          quantitySold: record.quantitySold,
          totalAmount: record.totalAmount,
          date: record.date,
          discountAppliedPercentage: record.discountAppliedPercentage,
          batchId: record.batchId,
          ...(uploadId && { uploadId }),
        });
      }

      await Sale.insertMany(saleDocuments, { session, ordered: true });
      const operations = stockUpdateOps([...batchesByInventoryKey.values()].flat());
      if (operations.length > 0) {
        const result = await Batch.bulkWrite(operations, { session, ordered: true });
        if (result.modifiedCount !== operations.length) {
          throw new Error("Inventory changed during sale processing; transaction aborted");
        }
      }
      // Remember exactly how much stock this upload took from each batch, in the
      // same transaction, so removing the upload can put it back.
      if (uploadId && deductions.size > 0) {
        await Upload.updateOne(
          { _id: uploadId },
          {
            $push: {
              stockDeductions: {
                $each: [...deductions.values()].map(({ id, quantity }) => ({ batch: id, quantity })),
              },
            },
          },
          { session },
        );
      }
    });
  } finally {
    await session.endSession();
  }
};

export const getSales = async (ownerId, filters = {}, options = {}) => {
  if (filters.storeId && !mongoose.isValidObjectId(filters.storeId))
    throw invalidRequest("Invalid store ID");
  if (filters.productId && !mongoose.isValidObjectId(filters.productId))
    throw invalidRequest("Invalid product ID");

  const { page, limit, skip } = pagination(options);
  const sort = options.sort || { date: -1 };
  const query = { ...filters, owner: ownerId };
  const [sales, total] = await Promise.all([
    Sale.find(query)
      .populate("productId", "sku name")
      .populate("storeId", "storeCode name")
      .sort(sort)
      .skip(skip)
      .limit(limit)
      .lean(),
    Sale.countDocuments(query),
  ]);

  return { sales, pagination: { total, page, pages: Math.ceil(total / limit), limit } };
};
