import time
from datetime import datetime, timezone
from typing import Literal, Optional

import numpy as np
import pandas as pd
from bson import ObjectId
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from .database import get_database
from .forecasting import run

app = FastAPI(title="FreshFlow demand forecast", version="3.0")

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


async def _load(db, owner: ObjectId):
    """Daily sales per product-store, every batch, and product details for one account.
    The whole account is used for training even when one store is asked for:
    a model that sees every store learns more."""
    daily = await db["sales"].aggregate([
        {"$match": {"owner": owner}},
        {"$group": {
            "_id": {"p": "$productId", "s": "$storeId",
                    "d": {"$dateTrunc": {"date": "$date", "unit": "day"}}},
            "qty": {"$sum": "$quantitySold"},
            "revenue": {"$sum": "$totalAmount"},
            "discountQty": {"$sum": {"$multiply": ["$quantitySold", {"$ifNull": ["$discountAppliedPercentage", 0]}]}},
        }},
    ], allowDiskUse=True).to_list(length=None)
    if not daily:
        return None, None, None

    sales = pd.DataFrame({
        "productId": [str(r["_id"]["p"]) for r in daily],
        "storeId": [str(r["_id"]["s"]) for r in daily],
        "date": pd.to_datetime([r["_id"]["d"] for r in daily]).tz_localize(None).normalize(),
        "qty": [float(r["qty"]) for r in daily],
        "revenue": [float(r["revenue"]) for r in daily],
        "discount": [float(r["discountQty"]) / float(r["qty"]) if r["qty"] else 0.0 for r in daily],
    })

    batch_docs = await db["batches"].find(
        {"owner": owner},
        {"productId": 1, "storeId": 1, "initialQuantity": 1, "receivedDate": 1, "expirationDate": 1},
    ).to_list(length=None)
    batches = pd.DataFrame({
        "productId": [str(b["productId"]) for b in batch_docs],
        "storeId": [str(b["storeId"]) for b in batch_docs],
        "initial": [float(b["initialQuantity"]) for b in batch_docs],
        "received": pd.to_datetime([b["receivedDate"] for b in batch_docs]),
        "expiry": pd.to_datetime([b["expirationDate"] for b in batch_docs]),
        "order": [str(b["_id"]) for b in batch_docs],
    })
    if not batches.empty:
        for col in ("received", "expiry"):
            if getattr(batches[col].dt, "tz", None) is not None:
                batches[col] = batches[col].dt.tz_localize(None)

    product_docs = await db["products"].find(
        {"owner": owner},
        {"category": 1, "unit": 1, "shelfLife": 1, "sellingPrice": 1},
    ).to_list(length=None)
    products = pd.DataFrame({
        "productId": [str(p["_id"]) for p in product_docs],
        "category": [p.get("category") for p in product_docs],
        "unit": [p.get("unit", "pcs") for p in product_docs],
        "shelfLife": [p.get("shelfLife") for p in product_docs],
        "sellingPrice": [float(p.get("sellingPrice") or 0) for p in product_docs],
    })
    return sales, batches, products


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
