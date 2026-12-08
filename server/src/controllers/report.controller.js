import {
  generateDailyReport,
  getLatestReport,
  getReport,
  getReportPdf,
  listReports,
  markSuggestion,
} from "../services/report.service.js";

export const createDailyReport = async (req, res) => {
  const result = await generateDailyReport(req.user.id, req.body?.storeId || null);
  return res.status(201).json({ success: true, data: result });
};

export const getReports = async (req, res) => {
  const result = await listReports(req.user.id, req.query);
  return res.status(200).json({ success: true, ...result });
};

export const getLatest = async (req, res) => {
  const report = await getLatestReport(req.user.id, req.query.storeId || null);
  return res.status(200).json({ success: true, data: report });
};

export const getOneReport = async (req, res) => {
  const report = await getReport(req.user.id, req.params.id);
  return res.status(200).json({ success: true, data: report });
};

export const downloadReportPdf = async (req, res) => {
  const { buffer, fileName } = await getReportPdf(req.user.id, req.params.id);
  res.setHeader("Content-Type", "application/pdf");
  res.setHeader("Content-Disposition", `attachment; filename="${fileName}"`);
  return res.status(200).send(buffer);
};

export const updateSuggestion = async (req, res) => {
  const suggestion = await markSuggestion(req.user.id, req.params.id, req.body || {});
  return res.status(200).json({ success: true, data: suggestion });
};
