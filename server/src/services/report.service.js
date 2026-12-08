import mongoose from "mongoose";
import env from "../config/env.js";
import { DailyReport } from "../models/DailyReport.model.js";
import { Suggestion, USER_STATUSES } from "../models/Suggestion.model.js";
import { restoreWrittenOff, writeOffBatches, writeOffOrderOnly } from "./inventory.service.js";

const httpError = (status, message) => Object.assign(new Error(message), { status });
const objectId = (value, label) => {
  if (!mongoose.isValidObjectId(value)) throw httpError(400, `Invalid ${label}`);
  return new mongoose.Types.ObjectId(String(value));
};

const callAi = async (path, options = {}) => {
  let response;
  try {
    response = await fetch(`${env.ai_service_url}${path}`, options);
  } catch {
    throw httpError(502, "The AI service is unreachable. Make sure it is running.");
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw httpError(response.status, payload?.detail || payload?.message || "The AI service request failed");
  }
  return response;
};

// Forecast, decide and save today's report (replaces today's earlier one).
// Requests for the same report while one is being made (a second tab, a double
// click) wait for that one instead of making their own: two runs at once would
// each replace the other's suggestions.
const inFlight = new Map();

export const generateDailyReport = (ownerId, storeId = null) => {
  const body = { owner_id: String(ownerId) };
  if (storeId) body.store_id = String(objectId(storeId, "store ID"));
  const key = `${body.owner_id}:${body.store_id || "all"}`;
  if (!inFlight.has(key)) {
    // expired very-fresh leftovers are thrown out without a to-do
    const run = writeOffOrderOnly(ownerId)
      .then(() =>
        callAi("/reports/daily", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }),
      )
      .then((response) => response.json())
      .finally(() => inFlight.delete(key));
    inFlight.set(key, run);
  }
  return inFlight.get(key);
};

export const listReports = async (ownerId, { storeId, page, limit } = {}) => {
  const filters = { owner: ownerId, storeId: storeId ? objectId(storeId, "store ID") : null };
  const pageNumber = Math.max(1, Number.parseInt(page, 10) || 1);
  const pageSize = Math.min(60, Math.max(1, Number.parseInt(limit, 10) || 14));
  const [reports, total] = await Promise.all([
    DailyReport.find(filters)
      .select("reportDate dataThrough storeId generatedAt headline staleDays runSeconds stores.name stores.storeId")
      .sort({ reportDate: -1 })
      .skip((pageNumber - 1) * pageSize)
      .limit(pageSize)
      .lean(),
    DailyReport.countDocuments(filters),
  ]);
  return { reports, pagination: { total, page: pageNumber, pages: Math.ceil(total / pageSize), limit: pageSize } };
};

// The report with the owner's current Done / Skipped marks on its suggestions.
const withMarks = async (report) => {
  const marks = await Suggestion.find({ reportId: report._id })
    .select("userStatus userNote userStatusAt status outcome")
    .lean();
  const byId = new Map(marks.map((m) => [String(m._id), m]));
  for (const store of report.stores || []) {
    const items = [...(store.dataSteps || []), ...(store.tables || []).flatMap((t) => t.items)];
    for (const item of items) {
      const mark = byId.get(String(item._id));
      if (mark) Object.assign(item, { userStatus: mark.userStatus ?? null, userNote: mark.userNote, status: mark.status });
    }
  }
  return report;
};

export const getReport = async (ownerId, reportId) => {
  const report = await DailyReport.findOne({ _id: objectId(reportId, "report ID"), owner: ownerId }).lean();
  if (!report) throw httpError(404, "Report not found");
  return withMarks(report);
};

export const getLatestReport = async (ownerId, storeId = null) => {
  const report = await DailyReport.findOne({ owner: ownerId, storeId: storeId ? objectId(storeId, "store ID") : null })
    .sort({ reportDate: -1, generatedAt: -1 })
    .lean();
  return report ? withMarks(report) : null;
};

export const getReportPdf = async (ownerId, reportId) => {
  const id = objectId(reportId, "report ID");
  const exists = await DailyReport.exists({ _id: id, owner: ownerId });
  if (!exists) throw httpError(404, "Report not found");
  const response = await callAi(`/reports/${id}/pdf?owner_id=${encodeURIComponent(String(ownerId))}`);
  return {
    buffer: Buffer.from(await response.arrayBuffer()),
    fileName: (response.headers.get("content-disposition") || "").match(/filename="([^"]+)"/)?.[1] || "freshflow-report.pdf",
  };
};

export const markSuggestion = async (ownerId, suggestionId, { status, note } = {}) => {
  if (status !== null && status !== undefined && !USER_STATUSES.includes(status)) {
    throw httpError(400, `Status must be one of: ${USER_STATUSES.join(", ")}, or empty to clear it`);
  }
  const id = objectId(suggestionId, "suggestion ID");
  const current = await Suggestion.findOne({ _id: id, owner: ownerId }).lean();
  if (!current) throw httpError(404, "Suggestion not found");

  const update = { userStatus: status ?? null, userStatusAt: new Date() };
  if (note !== undefined) update.userNote = String(note).slice(0, 500);

  // Done on "take this off the shelf" writes the expired batches off; un-marking
  // puts them back.
  if (current.type === "remove_expired") {
    const done = status === "done";
    if (done && !current.writtenOff?.length && current.productId) {
      update.writtenOff = await writeOffBatches(ownerId, {
        storeId: current.storeId,
        productId: current.productId,
        batchIds: current.details?.batches || [],
      });
    } else if (!done && current.writtenOff?.length) {
      await restoreWrittenOff(ownerId, current.writtenOff);
      update.writtenOff = [];
    }
  }

  return Suggestion.findOneAndUpdate(
    { _id: id, owner: ownerId },
    { $set: update },
    { new: true, projection: { userStatus: 1, userNote: 1, userStatusAt: 1, key: 1, title: 1 } },
  ).lean();
};
