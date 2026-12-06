import { Router } from "express";
import { generatePrediction, getLatestPrediction } from "../controllers/prediction.controller.js";

const predictionRouter = Router();

predictionRouter.post("/generate", generatePrediction);
predictionRouter.get("/latest", getLatestPrediction);

export default predictionRouter;
