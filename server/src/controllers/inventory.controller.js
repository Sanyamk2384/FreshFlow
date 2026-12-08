import mongoose from "mongoose";
import { parseInventoryCsv } from "../utils/csvParser.js";
import { runTrackedUpload } from "../services/upload.service.js";
import { readCsvOptions } from "../utils/csvOptions.js";
import { BATCH_STATUSES } from "../utils/batchStatus.js";
import {
  saveInventoryBatch,
  addBatches,
  deleteBatch,
  updateBatch,
  getBatches,
  getBatchIds,
  getInventorySummary,
  writeOffOldExpired,
} from "../services/inventory.service.js";

export const uploadInventoryCsv = async (req, res) => {
  if (!req.file) {
    return res
      .status(400)
      .json({ success: false, message: "Please upload a valid CSV file." });
  }

  const result = await runTrackedUpload({
    type: "inventory",
    file: req.file,
    user: req.user,
    options: readCsvOptions(req, "inventory"),
    parse: parseInventoryCsv,
    save: saveInventoryBatch,
  });
  return res.status(200).json({ success: true, ...result });
};

export const addInventoryBatch = async (req, res) => {
  try {
    const batch = await addBatches(req.body, req.user.id);
    return res.status(201).json({
      success: true,
      message: "Batch created successfully",
      data: batch,
    });
  } catch (error) {
    return res
      .status(error.status || 400)
      .json({ success: false, message: error.message });
  }
};

// Reads the list filters shared by the list, ids and summary endpoints.
// Returns { filters } or { error } with a message for a 400 response.
const readBatchFilters = (query) => {
  const { storeId, productId, status, search, category } = query;
  const filters = {};
  if (storeId) {
    if (!mongoose.isValidObjectId(storeId)) return { error: "Invalid store ID" };
    filters.storeId = storeId;
  }
  if (productId) {
    if (!mongoose.isValidObjectId(productId)) return { error: "Invalid product ID" };
    filters.productId = productId;
  }
  if (status) {
    if (!BATCH_STATUSES.includes(status)) return { error: "Invalid status" };
    filters.status = status;
  }
  if (typeof search === "string" && search.trim()) filters.search = search.slice(0, 100);
  if (typeof category === "string" && category.trim()) filters.category = category;
  return { filters };
};

export const getInventoryBatches = async (req, res) => {
  const { page, limit, sortField, sortOrder } = req.query;
  const { filters, error } = readBatchFilters(req.query);
  if (error) return res.status(400).json({ success: false, message: error });

  const options = { page, limit };
  if (sortField) {
    const allowedSortFields = [
      "expirationDate",
      "receivedDate",
      "quantityRemaining",
      "batchId",
    ];
    if (!allowedSortFields.includes(sortField))
      return res
        .status(400)
        .json({ success: false, message: "Invalid sort field" });
    options.sort = { [sortField]: sortOrder === "desc" ? -1 : 1 };
  }

  const result = await getBatches(req.user.id, filters, options);
  return res.status(200).json({ success: true, ...result });
};

export const getInventoryBatchIds = async (req, res) => {
  const { filters, error } = readBatchFilters(req.query);
  if (error) return res.status(400).json({ success: false, message: error });
  const result = await getBatchIds(req.user.id, filters);
  return res.status(200).json({ success: true, ...result });
};

export const writeOffExpiredStock = async (req, res) => {
  const { filters, error } = readBatchFilters(req.query);
  if (error) return res.status(400).json({ success: false, message: error });
  const result = await writeOffOldExpired(req.user.id, { storeId: filters.storeId });
  return res.status(200).json({ success: true, data: result });
};

export const getInventoryStatusSummary = async (req, res) => {
  const { filters, error } = readBatchFilters(req.query);
  if (error) return res.status(400).json({ success: false, message: error });
  const summary = await getInventorySummary(req.user.id, { storeId: filters.storeId });
  return res.status(200).json({ success: true, data: summary });
};

export const updateinventoryBatch = async (req, res) => {
  try {
    const updatedBatch = await updateBatch(req.params.id, req.body, req.user.id);
    return res.status(200).json({
      success: true,
      message: "Batch updated successfully",
      data: updatedBatch,
    });
  } catch (error) {
    return res
      .status(error.status || 400)
      .json({ success: false, message: error.message });
  }
};

export const deleteInventoryBatch = async (req, res) => {
  try {
    const result = await deleteBatch(req.params.id, req.user.id);
    return res.status(200).json({ success: true, ...result });
  } catch (error) {
    return res
      .status(error.status || 400)
      .json({ success: false, message: error.message });
  }
};
