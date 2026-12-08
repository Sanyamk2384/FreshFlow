import time
from datetime import date, datetime, timezone
from typing import Literal, Optional

import numpy as np
import pandas as pd
from bson import ObjectId
from fastapi import Depends, FastAPI, HTTPException, Response
from pydantic import BaseModel, Field

from .database import get_database
from .data import load_sales_data as _load
from .forecasting import run
from . import daily_report, pdf_report

app = FastAPI(title="FreshFlow demand forecast and daily report", version="4.0")

MODEL_NAME = "global_gbm"


class ProductPredictionRequest(BaseModel):
    owner_id: str = Field(..., description="Account (User ObjectId) whose data to forecast")
    store_id: Optional[str] = Field(None, description="Only report this store's forecasts")
    product_id: Optional[str] = Field(None, description="Only report this product's forecasts")
    forecast_days: int = Field(default=30, ge=1, le=120, description="Days ahead to forecast")
    evaluate: bool = Field(default=True, description="Also backtest on the last 28 days")
    # Accepted for older clients; there is now one model.
    model_type: Optional[Literal["random_forest", "gradient_boosting", "global_gbm"]] = None


def _object_id(value: Optional[str], label: str) -> Optional[ObjectId]:
    if not value:
        return None
    try:
        return ObjectId(value)
    except Exception:
        raise HTTPException(status_code=400, detail=f"Invalid {label} format.")


def _note(used_model: bool, history_days: int) -> str:
    if not used_model:
        return "Recent average (not enough history for the model yet)"
    if history_days < 28:
        return "Model forecast, new product (under 4 weeks of sales)"
    return "Model forecast"


@app.post("/predict/products")
async def generate_product_sales_prediction(request: ProductPredictionRequest, db=Depends(get_database)):
    owner = _object_id(request.owner_id, "owner_id")
    store = _object_id(request.store_id, "store_id")
    product = _object_id(request.product_id, "product_id")

    started = time.perf_counter()
    sales, batches, products = await _load(db, owner)
    if sales is None:
        raise HTTPException(status_code=404, detail="No sales data found for this account yet.")

    try:
        result = run(sales, batches, products, request.forecast_days, evaluate=request.evaluate)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    panel = result["panel"]
    price = dict(zip(products["productId"], products["sellingPrice"]))
    series = []
    by_product: dict[str, dict] = {}
    for i, (pid, sid) in enumerate(panel.keys):
        if store and sid != str(store):
            continue
        if product and pid != str(product):
            continue
        daily = [round(float(v), 3) for v in result["daily"][i]]
        total = float(np.sum(result["daily"][i]))
        history = int(result["historyDays"][i])
        series.append({
            "productId": ObjectId(pid),
            "storeId": ObjectId(sid),
            "daily": daily,
            "totalQuantity": round(total, 3),
            "historyDays": history,
        })
        agg = by_product.setdefault(pid, {"qty": 0.0, "history": 0})
        agg["qty"] += total
        agg["history"] = max(agg["history"], history)

    days = request.forecast_days
    product_forecasts = [
        {
            "productId": ObjectId(pid),
            "predictedTotalQuantity": round(agg["qty"], 2),
            "predictedTotalRevenue": round(agg["qty"] * price.get(pid, 0), 2),
            "dailyAverageQuantity": round(agg["qty"] / days, 3),
            "confidenceNote": _note(result["usedModel"], agg["history"]),
        }
        for pid, agg in by_product.items()
    ]

    start = result["forecastStartDate"]
    report_doc = {
        "owner": owner,
        "storeId": store,
        "productIdFilter": product,
        "modelUsed": MODEL_NAME,
        "forecastDays": days,
        "forecastStartDate": datetime(start.year, start.month, start.day, tzinfo=timezone.utc),
        "trainingDays": result["trainingDays"],
        "totalProductsAnalyzed": len(product_forecasts),
        "productForecasts": product_forecasts,
        "seriesForecasts": series,
        "metrics": result["metrics"],
        "discountLift": result["discountLift"],
        "runSeconds": round(time.perf_counter() - started, 1),
        "createdAt": datetime.now(timezone.utc),
        "updatedAt": datetime.now(timezone.utc),
    }
    inserted = await db["predictionreports"].insert_one(report_doc)

    return {
        "status": "success",
        "message": f"Daily sales forecast for the next {days} days from {start.isoformat()}.",
        "reportId": str(inserted.inserted_id),
        "forecastDays": days,
        "forecastStartDate": start.isoformat(),
        "totalProducts": len(product_forecasts),
        "totalSeries": len(series),
        "metrics": result["metrics"],
        "runSeconds": report_doc["runSeconds"],
    }


class DailyReportRequest(BaseModel):
    owner_id: str = Field(..., description="Account (User ObjectId)")
    store_id: Optional[str] = Field(None, description="Only this store (default: every store of the account)")
    report_date: Optional[date] = Field(None, description="The day the report is for (default: today, UTC)")


@app.post("/reports/daily")
async def create_daily_report(request: DailyReportRequest, db=Depends(get_database)):
    """Forecast, decide and save today's report with its suggestions. Making it
    again on the same day replaces that day's report."""
    owner = _object_id(request.owner_id, "owner_id")
    store = _object_id(request.store_id, "store_id")
    try:
        doc = await daily_report.generate(db, owner, store, request.report_date)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {
        "status": "success",
        "reportId": str(doc["_id"]),
        "reportDate": doc["reportDate"].date().isoformat(),
        "dataThrough": doc["dataThrough"].date().isoformat(),
        "headline": doc["headline"],
        "runSeconds": doc["runSeconds"],
    }


@app.get("/reports/{report_id}/pdf")
async def daily_report_pdf(report_id: str, owner_id: str, db=Depends(get_database)):
    owner = _object_id(owner_id, "owner_id")
    rid = _object_id(report_id, "report_id")
    report = await db["dailyreports"].find_one({"_id": rid, "owner": owner})
    if not report:
        raise HTTPException(status_code=404, detail="Report not found.")
    # Done / Skipped marks made in the app since the report was made.
    marks = {}
    async for s in db["suggestions"].find({"reportId": rid, "userStatus": {"$ne": None}}, {"key": 1, "userStatus": 1}):
        marks[s["key"]] = s["userStatus"]
    for store in report["stores"]:
        for items in store["sections"].values():
            for s in items:
                if s["key"] in marks:
                    s["userStatus"] = marks[s["key"]]
    user = await db["users"].find_one({"_id": owner}, {"name": 1})
    pdf = pdf_report.render(report, user.get("name") if user else None)
    name = f"freshflow-report-{report['reportDate'].date().isoformat()}.pdf"
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})
