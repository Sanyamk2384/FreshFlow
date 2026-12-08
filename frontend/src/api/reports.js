import { apiClient } from "./client.js";

const scope = (storeId) => (storeId ? { storeId } : {});

// Makes today's report (forecast + suggestions). Can take up to a minute.
export const createDailyReport = (storeId) =>
  apiClient.post("/reports/daily", scope(storeId), { timeout: 300_000 }).then((r) => r.data.data);
export const getLatestReport = (storeId) =>
  apiClient.get("/reports/latest", { params: scope(storeId) }).then((r) => r.data.data);
export const getReport = (id) => apiClient.get(`/reports/${id}`).then((r) => r.data.data);
export const listReports = (storeId, page = 1) =>
  apiClient.get("/reports", { params: { ...scope(storeId), page } }).then((r) => r.data);
export const markSuggestion = (id, status) =>
  apiClient.patch(`/reports/suggestions/${id}`, { status }).then((r) => r.data.data);

export const downloadReportPdf = async (id) => {
  const response = await apiClient.get(`/reports/${id}/pdf`, { responseType: "blob", timeout: 120_000 });
  const name =
    response.headers["content-disposition"]?.match(/filename="([^"]+)"/)?.[1] || "freshflow-report.pdf";
  const url = URL.createObjectURL(response.data);
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
};
