import { Router } from "express";
import saleRoute from "./sale.route.js";
import reportRouter from "./riskReport.route.js";
import inventoryRoute from "./inventory.route.js";
import storeRouter from "./store.route.js";
import productRouter from "./product.route.js";
import inventoryAnalysisRouter from "./invenotryAnalysis.route.js";
import authRouter from "./auth.route.js";
import predictionRouter from "./prediction.route.js";
import uploadRouter from "./upload.route.js";
import bulkDeleteRouter from "./bulkDelete.route.js";
import columnMappingRouter from "./columnMapping.route.js";
import reportsRouter from "./report.route.js";
import { requireAuth } from "../middlewares/auth.middleware.js";

const router = Router();

router.use("/auth", authRouter);

router.use("/sale", requireAuth, saleRoute);
router.use("/riskReport", requireAuth, reportRouter);
router.use("/inventory", requireAuth, inventoryRoute);
router.use("/product", requireAuth, productRouter);
router.use("/store", requireAuth, storeRouter);
router.use("/inventoryAnalysis", requireAuth, inventoryAnalysisRouter);
router.use("/predict", requireAuth, predictionRouter);
router.use("/uploads", requireAuth, uploadRouter);
router.use("/bulk-delete", requireAuth, bulkDeleteRouter);
router.use("/column-mappings", requireAuth, columnMappingRouter);
router.use("/reports", requireAuth, reportsRouter);

export default router;
