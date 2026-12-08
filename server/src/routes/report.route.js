import { Router } from "express";
import {
  createDailyReport,
  downloadReportPdf,
  getLatest,
  getOneReport,
  getReports,
  updateSuggestion,
} from "../controllers/report.controller.js";

const reportsRouter = Router();

reportsRouter.post("/daily", createDailyReport);
reportsRouter.get("/", getReports);
reportsRouter.get("/latest", getLatest);
reportsRouter.patch("/suggestions/:id", updateSuggestion);
reportsRouter.get("/:id", getOneReport);
reportsRouter.get("/:id/pdf", downloadReportPdf);

export default reportsRouter;
